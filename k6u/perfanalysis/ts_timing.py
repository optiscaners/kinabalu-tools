#!/usr/bin/env python3
"""Timing accuracy of the box time series (interval data) against transmit and receive times.

  ts_timing <signals.csv> [--tx <can_send_trc_tx.csv>] [--blf <file.blf> ...] [-o ts_timing.json]
            [--plot ts_timing.svg]

<signals.csv> is the mongo_signals export of the sequence counter signals, one column per
channel (<name>_C02 ... <name>_C20 -> Can2 ... Can20). Each row is one time series record:
Tm is the record time of the box (UTC, 10 ms resolution), the value is the newest counter
of the channel at that time. The counter identifies the frame the value comes from.

Per record and channel:
  L_rx = Tm - t_rx(seq, channel)      t_rx: box receive time of the frame in the BLF
                                       (same clock as Tm, about 0.5 ms accuracy)
  L_tx = Tm - (t_tx(seq) + offset)    t_tx: PC time after send() (can_send_trc --tx-log)
                                       offset: box - PC clock, from the trigger frame
                                       (BLF receive time - PC transmit time), else the
                                       median of t_rx - t_tx over the counter frames, else --offset
The jitter is L - median(L) per channel. Also:
  - record interval: Tm(r) - Tm(r-1) over all records;
  - stale values: records where a channel has the same counter as in the record before;
  - sender: t_rx - t_tx - offset per counter frame (quality of the PC transmit times).

--plot writes an SVG drawing over the test time: TX -> RX per counter frame
(t_rx - t_tx - offset), L_rx and L_tx per record, each with its p50 and p99.
"""

import argparse
import csv
import json
import math
import re
import statistics
import sys
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

import can

DEFAULT_ID = 0x102
DEFAULT_GROUPS = ["MCMCAN=2-12", "SPI=13-20"]
CHANNEL_RE = re.compile(r"_C(\d+)$")


# -----------------------------------------------------------------------------
# Statistics
# -----------------------------------------------------------------------------

def pct(values, p):
    v = sorted(values)
    if not v:
        return float("nan")
    k = (len(v) - 1) * p / 100.0
    lo, hi = math.floor(k), math.ceil(k)
    return v[lo] + (v[hi] - v[lo]) * (k - lo)


def stats_ms(values):
    """Statistics of values in s, result in ms (rounded to 0.01 ms)."""
    if not values:
        return None
    ms = [v * 1e3 for v in values]
    r = {"n": len(ms), "mean": statistics.fmean(ms), "sd": statistics.pstdev(ms), "min": min(ms),
         "p1": pct(ms, 1), "p50": pct(ms, 50), "p99": pct(ms, 99), "max": max(ms),
         "p99_abs": pct([abs(v) for v in ms], 99)}
    return {k: (round(v, 2) if isinstance(v, float) else v) for k, v in r.items()}


def jitter(values):
    """values - median(values)."""
    if not values:
        return []
    med = statistics.median(values)
    return [v - med for v in values]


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

def read_signals(path):
    """[(Tm, {channel: seq})] from the mongo_signals CSV, sorted by Tm."""
    with open(path, encoding="utf-8", newline="") as f:
        sample = f.read(4096)
        f.seek(0)
        sep = ";" if sample.count(";") > sample.count(",") else ","
        reader = csv.reader(f, delimiter=sep)
        header = next(reader)
        cols = {}
        for i, name in enumerate(header):
            m = CHANNEL_RE.search(name)
            if m:
                cols[i] = int(m.group(1))
        if "Tm" not in header or not cols:
            raise ValueError(f"{path}: needs a column Tm and signal columns <name>_C<channel>")
        i_tm = header.index("Tm")
        records = []
        for row in reader:
            if len(row) <= i_tm or not row[i_tm]:
                continue
            vals = {}
            for i, ch in cols.items():
                if i < len(row) and row[i].strip():
                    vals[ch] = int(float(row[i]))
            records.append((float(row[i_tm]), vals))
    records.sort(key=lambda r: r[0])
    return records


def read_tx(path, frame_id):
    """(tx[seq] = PC time of the counter frames, {id: [PC times]} of all frames)."""
    tx, by_id = {}, defaultdict(list)
    with open(path, encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            fid = int(row["id"], 16)
            t = float(row["tx_unix"])
            by_id[fid].append(t)
            if fid == frame_id and row["seq"] != "":
                tx.setdefault(int(row["seq"]), t)
    return tx, by_id


def read_blf(paths, frame_id, trigger_id):
    """(rx[seq][channel] = box time of the counter frames, first box time of the trigger frame)."""
    rx = defaultdict(dict)
    t_trigger = None
    for path in paths:
        with can.BLFReader(str(path)) as reader:
            for m in reader:
                if m.is_error_frame:
                    continue
                if trigger_id is not None and m.arbitration_id == trigger_id:
                    t_trigger = m.timestamp if t_trigger is None else min(t_trigger, m.timestamp)
                elif m.arbitration_id == frame_id and len(m.data) >= 4:
                    seq = int.from_bytes(bytes(m.data[0:4]), "little")
                    rx[seq].setdefault(m.channel, m.timestamp)
    return rx, t_trigger


# -----------------------------------------------------------------------------
# Analysis
# -----------------------------------------------------------------------------

def clock_offset(rx, tx, tx_by_id, t_trigger_rx, trigger_id, fallback):
    """(box - PC offset in s, source)."""
    if t_trigger_rx is not None and trigger_id in tx_by_id:
        return t_trigger_rx - tx_by_id[trigger_id][0], "trigger frame"
    if rx and tx:
        d = [statistics.median(rx[s].values()) - tx[s] for s in tx if s in rx]
        if d:
            return statistics.median(d), "median of the counter frames"
    if fallback is not None:
        return fallback, "--offset"
    return None, None


def analyze(records, rx, tx, offset, groups):
    chs = sorted({c for _, v in records for c in v})
    res = {"records": len(records), "channels": chs,
           "time_first": datetime.fromtimestamp(records[0][0], UTC).isoformat(timespec="milliseconds"),
           "time_last": datetime.fromtimestamp(records[-1][0], UTC).isoformat(timespec="milliseconds")}

    # record interval and stale values
    res["record_interval_ms"] = stats_ms([b[0] - a[0] for a, b in zip(records, records[1:])])
    stale = {c: sum(1 for a, b in zip(records, records[1:]) if c in a[1] and a[1].get(c) == b[1].get(c))
             for c in chs}
    res["stale"] = {f"Can{c}": n for c, n in stale.items()}

    l_rx, l_tx, miss_rx, miss_tx = defaultdict(list), defaultdict(list), 0, 0
    for tm, vals in records:
        for c, seq in vals.items():
            if rx:
                t = rx.get(seq, {}).get(c)
                if t is None:
                    miss_rx += 1
                else:
                    l_rx[c].append(tm - t)
            if tx and offset is not None:
                t = tx.get(seq)
                if t is None:
                    miss_tx += 1
                else:
                    l_tx[c].append(tm - (t + offset))

    def block(lat, missing):
        if not lat:
            return None
        allv = [v for c in chs for v in lat[c]]
        b = {"latency_ms": stats_ms(allv), "jitter_ms": stats_ms([j for c in chs for j in jitter(lat[c])]),
             "not_found": missing,
             "per_channel": {f"Can{c}": {"latency_ms": stats_ms(lat[c]), "jitter_ms": stats_ms(jitter(lat[c]))}
                             for c in chs if lat[c]},
             "groups": {}}
        for name, members in groups.items():
            m = [c for c in members if lat.get(c)]
            if m:
                b["groups"][name] = {"latency_ms": stats_ms([v for c in m for v in lat[c]]),
                                     "jitter_ms": stats_ms([j for c in m for j in jitter(lat[c])])}
        return b

    res["rx"] = block(l_rx, miss_rx)
    res["tx"] = block(l_tx, miss_tx)
    if rx and tx and offset is not None:
        res["sender_ms"] = stats_ms([statistics.median(rx[s].values()) - tx[s] - offset for s in tx if s in rx])

    parts = []
    for key, name in (("rx", "L_rx"), ("tx", "L_tx")):
        b = res[key]
        if b:
            lt, jt = b["latency_ms"], b["jitter_ms"]
            parts.append(f"{name} p50/p99/max {lt['p50']:.1f}/{lt['p99']:.1f}/{lt['max']:.1f} ms "
                         f"jitter sd/p99|j| {jt['sd']:.1f}/{jt['p99_abs']:.1f} ms")
    ri = res["record_interval_ms"]
    if ri:
        parts.append(f"record interval p50/sd {ri['p50']:.1f}/{ri['sd']:.1f} ms")
    res["headline"] = " | ".join(parts) or "no latency (needs --blf and/or --tx)"
    return res


def report(res):
    out = []
    w = out.append
    w(f"records {res['records']}, channels {len(res['channels'])}, {res['time_first']} .. {res['time_last']}")
    if res.get("offset_s") is not None:
        w(f"box - PC clock offset: {res['offset_s'] * 1e3:+.2f} ms ({res['offset_source']})")

    def line(name, s):
        return (f"  {name:<14} mean {s['mean']:8.2f} sd {s['sd']:7.2f} p1 {s['p1']:8.2f} p50 {s['p50']:8.2f} "
                f"p99 {s['p99']:8.2f} max {s['max']:8.2f} ms")

    for key, title in (("rx", "L_rx = Tm - BLF receive time (box clock)"),
                       ("tx", "L_tx = Tm - PC transmit time - offset")):
        b = res.get(key)
        if not b:
            w(f"{title}: not available")
            continue
        w(f"{title}" + (f", {b['not_found']} values without frame" if b["not_found"] else "") + ":")
        w(line("latency", b["latency_ms"]))
        w(line("jitter", b["jitter_ms"]))
        for n, g in b["groups"].items():
            w(line(f"{n} lat.", g["latency_ms"]))
            w(line(f"{n} jitter", g["jitter_ms"]))
        w("   per channel (latency):")
        for c, s in b["per_channel"].items():
            w(line(c, s["latency_ms"]))
    if res.get("sender_ms"):
        w("sender: BLF receive time - PC transmit time - offset (per counter frame):")
        w(line("sender", res["sender_ms"]))
    if res["record_interval_ms"]:
        w("record interval Tm(r) - Tm(r-1):")
        w(line("interval", res["record_interval_ms"]))
    stale = {k: v for k, v in res["stale"].items() if v}
    w(f"stale values (same counter as the record before): {stale or 'none'}")
    w(f"=> {res['headline']}")
    return "\n".join(out)


# -----------------------------------------------------------------------------
# Drawing (SVG, no plot library needed)
# -----------------------------------------------------------------------------

SVG_SURFACE = "#ffffff"
SVG_TEXT = "#191919"
SVG_TEXT2 = "#666666"
SVG_GRID = "#e6e6e6"
SVG_SERIES = "#257de0"


def series(records, rx, tx, offset):
    """Points (t in s, value in ms) for the drawing: sender, L_rx, L_tx."""
    sender = [(tx[s], (statistics.median(rx[s].values()) - tx[s] - offset) * 1e3)
              for s in sorted(tx) if s in rx] if rx and tx and offset is not None else []
    lrx, ltx = [], []
    for tm, vals in records:
        for c, seq in vals.items():
            if rx and (t := rx.get(seq, {}).get(c)) is not None:
                lrx.append((tm, (tm - t) * 1e3))
            if tx and offset is not None and (t := tx.get(seq)) is not None:
                ltx.append((tm, (tm - t - offset) * 1e3))
    return sender, lrx, ltx


def nice_ticks(lo, hi, n=5):
    if hi <= lo:
        hi = lo + 1.0
    raw = (hi - lo) / n
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    start = math.floor(lo / step) * step
    ticks = []
    v = start
    while v <= hi + step * 1e-9:
        ticks.append(round(v, 10))
        v += step
    if ticks[-1] < hi:
        ticks.append(round(ticks[-1] + step, 10))
    return ticks


def _fmt(v):
    return f"{v:g}"


def plot_svg(path, panels, t0, title):
    """panels: [(title, points [(t, ms)], y range or None)], one series per panel, shared time axis."""
    panels = [p for p in panels if p[1]]
    if not panels:
        return False
    width, left, right, top, ph, gap = 960, 64, 110, 48, 200, 56
    height = top + len(panels) * (ph + gap) + 10
    x_max = max(t for _, pts, _ in panels for t, _ in pts) - t0
    xt = nice_ticks(0.0, max(x_max, 1e-3))
    pw = width - left - right

    def sx(t):
        return left + (t - t0) / xt[-1] * pw

    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
           f'viewBox="0 0 {width} {height}" font-family="Segoe UI, Helvetica, Arial, sans-serif" font-size="12">',
           f'<rect width="{width}" height="{height}" fill="{SVG_SURFACE}"/>',
           f'<text x="{left}" y="24" font-size="15" font-weight="600" fill="{SVG_TEXT}">{title}</text>']
    for k, (ptitle, pts, yr) in enumerate(panels):
        y0 = top + k * (ph + gap) + 22
        vals = [v for _, v in pts]
        lo, hi = yr if yr else (min(vals), max(vals))
        yt = nice_ticks(lo, hi)

        def sy(v, y0=y0, yt=yt):
            return y0 + ph - (v - yt[0]) / (yt[-1] - yt[0]) * ph

        out.append(f'<text x="{left}" y="{y0 - 8}" font-size="13" font-weight="600" fill="{SVG_TEXT}">{ptitle}</text>')
        for v in yt:
            y = sy(v)
            out.append(f'<line x1="{left}" x2="{left + pw}" y1="{y:.1f}" y2="{y:.1f}" stroke="{SVG_GRID}"/>')
            out.append(f'<text x="{left - 6}" y="{y + 4:.1f}" text-anchor="end" fill="{SVG_TEXT2}">{_fmt(v)}</text>')
        out.append(f'<text x="14" y="{y0 + ph / 2:.1f}" fill="{SVG_TEXT2}" text-anchor="middle" '
                   f'transform="rotate(-90 14 {y0 + ph / 2:.1f})">ms</text>')
        for v in xt:
            x = sx(t0 + v)
            out.append(f'<line x1="{x:.1f}" x2="{x:.1f}" y1="{y0 + ph}" y2="{y0 + ph + 4}" stroke="{SVG_TEXT2}"/>')
            out.append(f'<text x="{x:.1f}" y="{y0 + ph + 17}" text-anchor="middle" fill="{SVG_TEXT2}">{_fmt(v)}</text>')
        out.append(f'<line x1="{left}" x2="{left + pw}" y1="{y0 + ph}" y2="{y0 + ph}" stroke="{SVG_TEXT2}"/>')
        out.append(f'<g fill="{SVG_SERIES}" fill-opacity="0.55">')
        out += [f'<circle cx="{sx(t):.1f}" cy="{sy(v):.1f}" r="2"/>' for t, v in pts]
        out.append("</g>")
        for name, q in (("p50", 50), ("p99", 99)):
            v = pct(vals, q)
            y = sy(v)
            out.append(f'<line x1="{left}" x2="{left + pw}" y1="{y:.1f}" y2="{y:.1f}" stroke="{SVG_TEXT}" '
                       f'stroke-width="1.5" stroke-dasharray="5 4"/>')
            out.append(f'<text x="{left + pw + 6}" y="{y + 4:.1f}" fill="{SVG_TEXT}">{name} {v:.2f} ms</text>')
    out.append(f'<text x="{left + pw / 2:.1f}" y="{height - 8}" text-anchor="middle" fill="{SVG_TEXT2}">'
               f'time since the first frame / record, s</text>')
    out.append("</svg>")
    Path(path).write_text("\n".join(out) + "\n", encoding="utf-8")
    return True


def plot(path, records, rx, tx, offset):
    sender, lrx, ltx = series(records, rx, tx, offset)
    starts = [p[0][0] for p in (sender, lrx, ltx) if p]
    if not starts:
        return False
    t0 = min(min(t for t, _ in p) for p in (sender, lrx, ltx) if p)
    lat = [v for _, v in lrx + ltx]
    yr = (min(lat), max(lat)) if lat else None
    return plot_svg(path, [
        ("TX \u2192 RX per frame: BLF receive time \u2212 PC transmit time \u2212 offset", sender, None),
        ("L_rx per record and channel: Tm \u2212 BLF receive time", lrx, yr),
        ("L_tx per record and channel: Tm \u2212 PC transmit time \u2212 offset", ltx, yr),
    ], t0, "Time series timing: TX and RX")


# -----------------------------------------------------------------------------
# Main
# -----------------------------------------------------------------------------

def parse_args(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("signals", type=Path, help="mongo_signals CSV of the counter signals (<name>_C<channel>)")
    ap.add_argument("--tx", type=Path, help="transmit time log of can_send_trc (--tx-log)")
    ap.add_argument("--blf", type=Path, nargs="+", help="BLF file(s) of the box")
    ap.add_argument("--id", type=lambda x: int(x, 0), default=DEFAULT_ID,
                    help=f"id of the counter frame, counter in bytes 0..3 little endian (default 0x{DEFAULT_ID:X})")
    ap.add_argument("--trigger-id", type=lambda x: int(x, 0), help="id of the trigger frame, for the clock offset")
    ap.add_argument("--offset", type=float, help="box - PC clock offset in s, if it cannot be measured")
    ap.add_argument("-g", "--group", action="append", help="channel group NAME=FIRST-LAST, repeatable "
                    f"(default {' '.join(DEFAULT_GROUPS)})")
    ap.add_argument("-o", "--output", type=Path, help="write the results as json")
    ap.add_argument("--plot", type=Path, help="write a drawing of the TX / RX time differences as SVG")
    return ap.parse_args(argv)


def run(args):
    records = read_signals(args.signals)
    if not records:
        raise ValueError(f"{args.signals}: no records")
    tx, tx_by_id = read_tx(args.tx, args.id) if args.tx else ({}, {})
    rx, t_trigger = read_blf(args.blf, args.id, args.trigger_id) if args.blf else ({}, None)
    offset, source = clock_offset(rx, tx, tx_by_id, t_trigger, args.trigger_id, args.offset)
    res = {"tool": "ts_timing", "signals": args.signals.name, "tx": args.tx.name if args.tx else None,
           "blf": [p.name for p in args.blf] if args.blf else [], "id": f"0x{args.id:X}",
           "offset_s": round(offset, 6) if offset is not None else None, "offset_source": source}
    res |= analyze(records, rx, tx, offset, parse_groups(args.group or DEFAULT_GROUPS))
    if args.plot and plot(args.plot, records, rx, tx, offset):
        res["plot"] = args.plot.name
    return res


def main(argv=None):
    args = parse_args(argv)
    try:
        res = run(args)
    except (OSError, ValueError, KeyError) as e:
        sys.exit(f"ERROR: {e}")
    print(report(res))
    if args.output:
        with open(args.output, "w", encoding="utf-8") as f:
            json.dump(res, f, indent=2)
            f.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
