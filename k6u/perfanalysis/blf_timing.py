#!/usr/bin/env python3
"""Timestamp accuracy of a box trace (BLF) on a parallel test bus.

  blf_timing <file.blf> [<file.blf> ...] [--trc <file.trc>] [-o blf_timing.json]

All channels of the box are wired to the same bus, so every channel receives a frame
at the same moment (< 1 us). The frames carry a 32-bit sequence counter (default:
id 0x102, bytes 0..3 little endian, as TS_T2_FD64 from tstrc.py); frames of the same
counter value on different channels are the same bus frame.

Measures:
  1. spread S_k = max - min of the channel timestamps of frame k, and the deviation
     d_i,k = t_i,k - median_i(t_i,k) per channel; statistics per channel and per
     channel group (default: MCMCAN Can2..12, SPI Can13..20);
  2. interval error per channel: for frames sent back-to-back, the gap between two
     timestamps on one channel must equal the length of the frame on the bus, which
     is calculated from the bit layout incl. stuff bits (--bitrate, --data-bitrate).
     e = measured gap - calculated length. Needs no reference clock and also shows
     errors common to all channels. Back-to-back pairs: frames with the same time in
     --trc, or every pair within a burst of --burst N frames (counter % N != 0);
  3. lost frames: counter values missing on a channel between its first and last frame;
  4. order of the channels within one frame (steps between consecutive timestamps),
     shows software timestamping in a read loop.
"""

import argparse
import json
import math
import re
import statistics
import sys
from collections import Counter, defaultdict
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path

import can

DEFAULT_ID = 0x102
DEFAULT_GROUPS = ["MCMCAN=2-12", "SPI=13-20"]
FD_DLC_LEN = [0, 1, 2, 3, 4, 5, 6, 7, 8, 12, 16, 20, 24, 32, 48, 64]


# -----------------------------------------------------------------------------
# Frame length on the bus
# -----------------------------------------------------------------------------

def _bits(value, n):
    return [(value >> (n - 1 - i)) & 1 for i in range(n)]


def _crc15(bits):
    crc = 0
    for b in bits:
        nxt = b ^ ((crc >> 14) & 1)
        crc = (crc << 1) & 0x7FFF
        if nxt:
            crc ^= 0x4599
    return crc


def _stuff_count(bits):
    """Number of dynamic stuff bits (after 5 equal bits, the stuff bit starts a new run)."""
    count, run, last = 0, 0, None
    for b in bits:
        if b == last:
            run += 1
        else:
            last, run = b, 1
        if run == 5:
            count += 1
            last, run = 1 - b, 1
    return count


def frame_bits(can_id, extended, fd, brs, data, stuffing=True):
    """(bits at the nominal rate, bits at the data rate) of one frame incl. 3 bits intermission.

    stuffing=False leaves out the dynamic stuff bits (the fixed stuff bits of the CAN FD CRC stay).
    """
    stuff_count = _stuff_count if stuffing else (lambda bits: 0)
    data_bits = [b for byte in data for b in _bits(byte, 8)]
    dlc = len(data) if not fd else FD_DLC_LEN.index(len(data))
    if extended:
        head = [0, *_bits(can_id >> 18, 11), 1, 1, *_bits(can_id & 0x3FFFF, 18)]
    else:
        head = [0, *_bits(can_id, 11)]
    if not fd:
        ctrl = [0, 0, 0, *_bits(dlc, 4)]  # standard: RTR, IDE, r0; extended: RTR, r1, r0; DLC
        stuffed = head + ctrl + data_bits
        stuffed += _bits(_crc15(stuffed), 15)
        return len(stuffed) + stuff_count(stuffed) + 1 + 2 + 7 + 3, 0
    # CAN FD: RRS, (IDE), FDF, res, BRS | ESI, DLC, data, stuff count, CRC (fixed stuff bits)
    arb = head + ([0] if extended else [0, 0]) + [1, 0, 1 if brs else 0]
    dat = [0, *_bits(dlc, 4), *data_bits]
    n_dyn = stuff_count(arb + dat)
    crc_len = 17 if len(data) <= 16 else 21
    fixed = math.ceil((4 + crc_len) / 4)  # fixed stuff bits incl. the one before the stuff count
    data_phase = len(dat) + n_dyn + 4 + crc_len + fixed + 1  # up to and incl. the CRC delimiter
    nominal = len(arb) + 2 + 7 + 3  # ACK slot + delimiter, EOF, intermission
    if brs:
        return nominal, data_phase
    return nominal + data_phase, 0


def frame_time(msg, bitrate, data_bitrate):
    nom, dat = frame_bits(msg.arbitration_id, msg.is_extended_id, msg.is_fd, msg.bitrate_switch, bytes(msg.data))
    return nom / bitrate + dat / data_bitrate


# -----------------------------------------------------------------------------
# Statistics
# -----------------------------------------------------------------------------

def pct(values, p):
    """Percentile with linear interpolation (values sorted or not)."""
    v = sorted(values)
    if not v:
        return float("nan")
    k = (len(v) - 1) * p / 100.0
    lo, hi = math.floor(k), math.ceil(k)
    return v[lo] + (v[hi] - v[lo]) * (k - lo)


def stats_us(values):
    """Statistics of values in s, result in us (rounded to 0.1 us)."""
    if not values:
        return None
    us = [v * 1e6 for v in values]
    absv = [abs(v) for v in us]
    r = {"n": len(us), "mean": statistics.fmean(us), "sd": statistics.pstdev(us), "min": min(us),
         "p1": pct(us, 1), "p50": pct(us, 50), "p99": pct(us, 99), "max": max(us), "p99_abs": pct(absv, 99)}
    return {k: (round(v, 1) if isinstance(v, float) else v) for k, v in r.items()}


def parse_groups(specs):
    groups = {}
    for spec in specs:
        name, _, rng = spec.partition("=")
        a, _, b = rng.partition("-")
        groups[name] = list(range(int(a), int(b or a) + 1))
    return groups


# -----------------------------------------------------------------------------
# Input
# -----------------------------------------------------------------------------

def read_blf(paths, frame_id, seq_start, seq_len):
    """rx[seq][channel] = timestamp, msgs[seq] = one message (for the frame length)."""
    rx = defaultdict(dict)
    msgs = {}
    dup = 0
    for path in paths:
        with can.BLFReader(str(path)) as reader:
            for m in reader:
                if m.arbitration_id != frame_id or m.is_error_frame or len(m.data) < seq_start + seq_len:
                    continue
                seq = int.from_bytes(m.data[seq_start:seq_start + seq_len], "little")
                if m.channel in rx[seq]:
                    dup += 1
                    continue
                rx[seq][m.channel] = m.timestamp
                msgs.setdefault(seq, m)
    return rx, msgs, dup


def trc_back_to_back(path, frame_id, seq_start, seq_len):
    """Counter values s whose frame has the same TRC time as frame s-1 (sent back-to-back)."""
    times = {}
    with open(path, encoding="ascii", errors="replace") as f:
        for line in f:
            if line.startswith(";"):
                continue
            p = line.split()
            if len(p) < 9 or not re.fullmatch(r"[0-9A-Fa-f]+", p[4]) or int(p[4], 16) != frame_id:
                continue
            data = bytes(int(x, 16) for x in p[8:])
            if len(data) >= seq_start + seq_len:
                times[int.from_bytes(data[seq_start:seq_start + seq_len], "little")] = float(p[1])
    return {s for s, t in times.items() if times.get(s - 1) == t}


# -----------------------------------------------------------------------------
# Analysis
# -----------------------------------------------------------------------------

def analyze(rx, msgs, groups, pairs, bitrate, data_bitrate, ts_point="eof"):
    chs = sorted({c for d in rx.values() for c in d})
    seqs = sorted(rx)
    res = {"channels": chs, "seq_first": seqs[0], "seq_last": seqs[-1], "frames": len(seqs),
           "time_first": datetime.fromtimestamp(min(rx[seqs[0]].values()), UTC).isoformat(timespec="milliseconds"),
           "time_last": datetime.fromtimestamp(max(rx[seqs[-1]].values()), UTC).isoformat(timespec="milliseconds")}

    # lost frames: missing between the first and last frame of the channel
    lost, outside = {}, {}
    for c in chs:
        have = [s for s in seqs if c in rx[s]]
        lo, hi = have[0], have[-1]
        lost[c] = (hi - lo + 1) - len(have)  # counter values missing between the channel's first and last frame
        outside[c] = sum(1 for s in seqs if s < lo or s > hi)
    res["lost"] = {f"Can{c}": n for c, n in lost.items()}
    res["not_in_file"] = {f"Can{c}": n for c, n in outside.items() if n}

    # 1. spread and deviation over the frames seen on all channels
    full = [s for s in seqs if len(rx[s]) == len(chs)]
    res["complete_frames"] = len(full)
    res["spread_us"] = stats_us([max(rx[s].values()) - min(rx[s].values()) for s in full])
    dev = defaultdict(list)
    for s in full:
        med = statistics.median(rx[s].values())
        for c, t in rx[s].items():
            dev[c].append(t - med)
    res["deviation_us"] = {f"Can{c}": stats_us(dev[c]) for c in chs}
    res["groups"] = {}
    for name, members in groups.items():
        m = [c for c in members if c in chs]
        if not m:
            continue
        res["groups"][name] = {
            "channels": m,
            "spread_us": stats_us([max(rx[s][c] for c in m) - min(rx[s][c] for c in m) for s in full]),
            "deviation_p99_abs_us": round(pct([abs(v) * 1e6 for c in m for v in dev[c]], 99), 1)}

    # 2. interval error of back-to-back frames
    if pairs:
        err, gaps, lengths = defaultdict(list), [], []
        for s in sorted(pairs):
            if s not in rx or s - 1 not in rx:
                continue
            ref = msgs[s] if ts_point == "eof" else msgs[s - 1]
            length = frame_time(ref, bitrate, data_bitrate)
            lengths.append(length)
            for c, t in rx[s].items():
                if c in rx[s - 1]:
                    gap = t - rx[s - 1][c]
                    gaps.append(gap)
                    err[c].append(gap - length)
        all_err = [e for c in chs for e in err[c]]
        res["interval"] = {
            "pairs": len(lengths), "ts_point": ts_point, "bitrate": bitrate, "data_bitrate": data_bitrate,
            "frame_us": stats_us(lengths), "gap_us": stats_us(gaps), "error_us": stats_us(all_err),
            "error_per_channel_us": {f"Can{c}": stats_us(err[c]) for c in chs if err[c]}}

    # 4. channel order within a frame
    steps = Counter()
    first = Counter()
    for s in full:
        order = sorted(rx[s].items(), key=lambda x: x[1])
        first[order[0][0]] += 1
        steps.update(round((b[1] - a[1]) * 1e6) for a, b in pairwise(order))
    res["order"] = {"steps_us": [[k, n] for k, n in steps.most_common(8)],
                    "first_channel": {f"Can{c}": n for c, n in first.most_common(5)}}

    sp, iv = res["spread_us"], res.get("interval")
    grp = " ".join(f"{n} {g['deviation_p99_abs_us']:.0f}" for n, g in res["groups"].items())
    res["headline"] = (f"S p50/p99/max {sp['p50']:.0f}/{sp['p99']:.0f}/{sp['max']:.0f} us | "
                       f"|d| p99 {grp} us | "
                       + (f"interval sd/p99|e| {iv['error_us']['sd']:.0f}/{iv['error_us']['p99_abs']:.0f} us | "
                          if iv and iv["error_us"] else "interval n/a | ")
                       + f"lost {sum(lost.values())}")
    return res


def frames_csv(rx, path, sep=","):
    chs = sorted({c for d in rx.values() for c in d})
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(sep.join(["seq", "time_median", "spread_us", *[f"d_Can{c}_us" for c in chs]]) + "\n")
        for s in sorted(rx):
            ts = rx[s]
            med = statistics.median(ts.values())
            row = [str(s), datetime.fromtimestamp(med, UTC).isoformat(timespec="microseconds"),
                   f"{(max(ts.values()) - min(ts.values())) * 1e6:.1f}"]
            row += [f"{(ts[c] - med) * 1e6:.1f}" if c in ts else "" for c in chs]
            f.write(sep.join(row) + "\n")


def report(res):
    out = []
    w = out.append
    w(f"frames {res['frames']} (counter {res['seq_first']}..{res['seq_last']}), complete on all "
      f"{len(res['channels'])} channels: {res['complete_frames']}, {res['time_first']} .. {res['time_last']}")
    lost = {k: v for k, v in res["lost"].items() if v}
    w(f"lost frames: {lost or 'none'}" + (f"; not in the file (start/end): {res['not_in_file']}"
                                           if res["not_in_file"] else ""))

    def line(name, s):
        return (f"  {name:<14} mean {s['mean']:8.1f} sd {s['sd']:7.1f} p1 {s['p1']:8.1f} p50 {s['p50']:8.1f} "
                f"p99 {s['p99']:8.1f} max {s['max']:8.1f} us")
    w("1. spread S_k (max - min over all channels):")
    w(line("all", res["spread_us"]))
    for n, g in res["groups"].items():
        w(line(f"{n}", g["spread_us"]) + f"   |d| p99 {g['deviation_p99_abs_us']:.1f} us")
    w("   deviation d_i from the median:")
    for c, s in res["deviation_us"].items():
        w(line(c, s))
    iv = res.get("interval")
    if iv and iv["error_us"]:
        w(f"2. interval error of back-to-back frames ({iv['pairs']} pairs, frame length "
          f"{iv['frame_us']['mean']:.1f} us calculated, timestamp at {iv['ts_point'].upper()}):")
        w(line("gap", iv["gap_us"]))
        w(line("error all", iv["error_us"]))
        for c, s in iv["error_per_channel_us"].items():
            w(line(c, s))
    else:
        w("2. interval error: no back-to-back frames (use --trc or --burst)")
    w(f"3. order: steps between consecutive channel timestamps [us, count]: {res['order']['steps_us']}")
    w(f"   first channel of a frame: {res['order']['first_channel']}")
    w(f"=> {res['headline']}")
    return "\n".join(out)


# -----------------------------------------------------------------------------
# Main
# -----------------------------------------------------------------------------

def parse_args(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("blf", nargs="+", type=Path, help="BLF file(s) of the box")
    ap.add_argument("--id", type=lambda x: int(x, 0), default=DEFAULT_ID,
                    help=f"id of the counter frame (default 0x{DEFAULT_ID:X})")
    ap.add_argument("--seq-bytes", default="0:4", help="counter position start:length in bytes, little endian "
                    "(default 0:4)")
    ap.add_argument("--trc", type=Path, help="TRC file that was sent: frames with the same time are back-to-back")
    ap.add_argument("--burst", type=int, default=0, help="without --trc: frames are sent in bursts of N "
                    "back-to-back frames, the first has counter %% N == 0")
    ap.add_argument("--bitrate", type=int, default=500000, help="nominal bit rate (default 500000)")
    ap.add_argument("--data-bitrate", type=int, default=5000000, help="data bit rate with BRS (default 5000000)")
    ap.add_argument("--ts-point", choices=["eof", "sof"], default="eof",
                    help="where the timestamp is taken in the frame (default eof)")
    ap.add_argument("-g", "--group", action="append", help="channel group NAME=FIRST-LAST, repeatable "
                    f"(default {' '.join(DEFAULT_GROUPS)})")
    ap.add_argument("-o", "--output", type=Path, help="write the results as json")
    ap.add_argument("--frames-csv", type=Path, help="write spread and deviations per frame as csv")
    return ap.parse_args(argv)


def run(args):
    start, _, length = args.seq_bytes.partition(":")
    start, length = int(start), int(length or 4)
    for p in args.blf:
        if not p.is_file():
            raise FileNotFoundError(f"{p} not found")
    rx, msgs, dup = read_blf(args.blf, args.id, start, length)
    if not rx:
        raise ValueError(f"no frames with id 0x{args.id:X} in {', '.join(map(str, args.blf))}")
    if args.trc:
        pairs = trc_back_to_back(args.trc, args.id, start, length)
    elif args.burst > 1:
        pairs = {s for s in rx if s % args.burst}
    else:
        pairs = set()
    res = {"tool": "blf_timing", "files": [p.name for p in args.blf], "id": f"0x{args.id:X}",
           "duplicates": dup}
    res |= analyze(rx, msgs, parse_groups(args.group or DEFAULT_GROUPS), pairs, args.bitrate,
                   args.data_bitrate, args.ts_point)
    if args.frames_csv:
        frames_csv(rx, args.frames_csv)
    return res


def main(argv=None):
    args = parse_args(argv)
    try:
        res = run(args)
    except (OSError, ValueError) as e:
        sys.exit(f"ERROR: {e}")
    print(report(res))
    if args.output:
        with open(args.output, "w", encoding="utf-8") as f:
            json.dump(res, f, indent=2)
            f.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
