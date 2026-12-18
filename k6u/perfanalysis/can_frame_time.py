#!/usr/bin/env python3
"""Duration of a CAN / CAN FD frame on the bus for a nominal and a data bit rate.

  can_frame_time <bitrate> <data_bitrate> [<dlc>] [--classic] [--no-brs] [--id <id>] [--extended] [--fill <byte>]

Without <dlc> one line per DLC is printed (CAN FD 0..15, classic CAN 0..8).
The duration includes the 3-bit intermission, so it is the time from the start of one
frame to the start of a frame sent back-to-back after it. The bit layout is the one of
blf_timing: dynamic stuff bits of the given payload (--fill), fixed stuff bits of the
CAN FD CRC field, error-active node (ESI = 0). The column "no stuff" leaves out the
dynamic stuff bits (shortest possible frame of this layout).
"""

import argparse
import sys

from k6u.perfanalysis.blf_timing import DEFAULT_ID, FD_DLC_LEN, frame_bits

UNITS = {"k": 1e3, "m": 1e6}


def parse_rate(text):
    """Bit rate in bit/s, accepts a suffix k or M (500k, 2M)."""
    t = text.strip().lower()
    factor = UNITS.get(t[-1:], 1)
    if factor != 1:
        t = t[:-1]
    try:
        value = float(t) * factor
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid bit rate: {text}") from None
    if value < 0:
        raise argparse.ArgumentTypeError(f"bit rate must be >= 0: {text}")
    return value


def frame_duration(dlc, bitrate, data_bitrate, fd=True, brs=True, can_id=DEFAULT_ID, extended=False,
                   fill=0x00, stuffing=True):
    """(duration in s, bits at the nominal rate, bits at the data rate)."""
    length = FD_DLC_LEN[dlc] if fd else min(dlc, 8)
    nom, dat = frame_bits(can_id, extended, fd, fd and brs, bytes([fill]) * length, stuffing=stuffing)
    return nom / bitrate + (dat / data_bitrate if dat else 0.0), nom, dat


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description="Duration of a CAN / CAN FD frame on the bus per DLC.")
    ap.add_argument("bitrate", type=parse_rate, help="nominal bit rate in bit/s (suffix k / M allowed)")
    ap.add_argument("data_bitrate", type=parse_rate,
                    help="data (fast) bit rate in bit/s, used for CAN FD with BRS only (suffix k / M allowed, "
                         "0 for classic CAN / without BRS)")
    ap.add_argument("dlc", type=int, nargs="?", help="DLC (CAN FD 0..15, classic 0..8); default: all")
    ap.add_argument("--classic", action="store_true", help="classic CAN frame instead of CAN FD")
    ap.add_argument("--no-brs", action="store_true", help="CAN FD without bit rate switch")
    ap.add_argument("--id", type=lambda s: int(s, 0), default=DEFAULT_ID,
                    help=f"frame id (for the stuff bits), default {DEFAULT_ID:#x}")
    ap.add_argument("--extended", action="store_true", help="29-bit id")
    ap.add_argument("--fill", type=lambda s: int(s, 0), default=0x00,
                    help="value of every payload byte (for the stuff bits), default 0x00")
    args = ap.parse_args(argv)
    max_dlc = 8 if args.classic else 15
    if args.dlc is not None and not 0 <= args.dlc <= max_dlc:
        ap.error(f"dlc must be 0..{max_dlc}")
    if args.bitrate == 0:
        ap.error("bitrate must be > 0")
    if not args.classic and not args.no_brs and args.data_bitrate == 0:
        ap.error("data_bitrate must be > 0 for CAN FD with BRS")
    if not 0 <= args.fill <= 0xFF:
        ap.error("--fill must be 0..0xFF")
    return args


def main(argv=None):
    args = parse_args(argv)
    fd = not args.classic
    brs = fd and not args.no_brs
    dlcs = [args.dlc] if args.dlc is not None else range(9 if args.classic else 16)
    kind = "classic CAN" if args.classic else ("CAN FD with BRS" if brs else "CAN FD without BRS")
    rates = f"{args.bitrate:.0f} bit/s" + (f" / {args.data_bitrate:.0f} bit/s" if brs else "")
    print(f"{kind}, {rates}, id {args.id:#x}{' (29 bit)' if args.extended else ''}, payload {args.fill:#04x}")
    print(f"{'DLC':>3} {'bytes':>5} {'bits nom':>8} {'bits data':>9} {'duration us':>11} {'no stuff us':>11}")
    for dlc in dlcs:
        common = dict(fd=fd, brs=brs, can_id=args.id, extended=args.extended, fill=args.fill)
        t, nom, dat = frame_duration(dlc, args.bitrate, args.data_bitrate, **common)
        t_min, _, _ = frame_duration(dlc, args.bitrate, args.data_bitrate, stuffing=False, **common)
        length = FD_DLC_LEN[dlc] if fd else dlc
        print(f"{dlc:>3} {length:>5} {nom:>8} {dat:>9} {t * 1e6:>11.2f} {t_min * 1e6:>11.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
