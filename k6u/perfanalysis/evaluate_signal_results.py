"""
evaluate_signal_results.py - summarizes a signal test result file (CSV, e.g.
examples/Pegasus20_Test_Results.csv) per channel and frequency and over all channels.

Usage:

    python evaluate_signal_results.py <results.csv> [-o summary.csv] [-d ;]

    -o  - additionally write the summary as CSV file
    -d  - delimiter of the input file (default: auto detect)

Per group ("channel", "frequency Hz"):
  signals             number of rows
  TXRX_pass %         count(TXRX_pass == True) / count(TXRX_pass)
  jitter min|max|mean|median
                      of JITTER_jitter_max_abs
  MATCHING_pass %     count(MATCHING_pass == True) / count(MATCHING_pass)
  missing matches     sum(MATCHING_missing_matches)

The global result uses the same parameters over all channels, once per frequency
and once over all rows. Empty cells are ignored (not counted).

Exit code: 0 = ok, 2 = usage / parse error.
"""

# == modules ==
import argparse
import csv
import statistics
import sys
from collections import defaultdict
from pathlib import Path

# == globals ==

COL_CHANNEL = "channel"
COL_FREQUENCY = "frequency Hz"
COL_TXRX_PASS = "TXRX_pass"
COL_JITTER = "JITTER_jitter_max_abs"
COL_MATCHING_PASS = "MATCHING_pass"
COL_MISSING = "MATCHING_missing_matches"
REQUIRED_COLUMNS = (COL_CHANNEL, COL_FREQUENCY, COL_TXRX_PASS, COL_JITTER, COL_MATCHING_PASS, COL_MISSING)

ALL = "all"

SUMMARY_COLUMNS = (
    "channel", "frequency Hz", "signals",
    "TXRX_pass %", "jitter_max_abs min", "jitter_max_abs max", "jitter_max_abs mean",
    "jitter_max_abs median", "MATCHING_pass %", "missing matches",
)


# == functions ==

def sort_key(value):
    """Numeric values first, in numeric order, then the others (e.g. 'all')."""
    try:
        return (0, float(value), "")
    except ValueError:
        return (1, 0.0, value)


def parse_bool(text):
    text = text.strip().lower()
    if text in ("true", "1", "yes"):
        return True
    if text in ("false", "0", "no"):
        return False
    if text == "":
        return None
    raise ValueError(f"no boolean: '{text}'")


def parse_float(text):
    text = text.strip()
    return float(text) if text else None


def read_rows(path, delimiter):
    with open(path, encoding="utf-8-sig", newline="") as f:
        if delimiter is None:
            sample = f.read(8192)
            f.seek(0)
            delimiter = csv.Sniffer().sniff(sample, delimiters=";,\t").delimiter
        reader = csv.DictReader(f, delimiter=delimiter)
        missing = [c for c in REQUIRED_COLUMNS if c not in (reader.fieldnames or [])]
        if missing:
            raise ValueError(f"missing column(s): {', '.join(missing)}")
        return list(reader)


class Group:
    def __init__(self):
        self.signals = 0
        self.txrx = []
        self.jitter = []
        self.matching = []
        self.missing = 0

    def add(self, row, line):
        try:
            txrx = parse_bool(row[COL_TXRX_PASS])
            jitter = parse_float(row[COL_JITTER])
            matching = parse_bool(row[COL_MATCHING_PASS])
            missing = parse_float(row[COL_MISSING])
        except ValueError as e:
            raise ValueError(f"line {line}: {e}") from None
        self.signals += 1
        if txrx is not None:
            self.txrx.append(txrx)
        if jitter is not None:
            self.jitter.append(jitter)
        if matching is not None:
            self.matching.append(matching)
        if missing is not None:
            self.missing += int(missing)

    @staticmethod
    def rate(values):
        return 100.0 * sum(values) / len(values) if values else None

    def summary(self):
        j = self.jitter
        return {
            "signals": self.signals,
            "TXRX_pass %": self.rate(self.txrx),
            "jitter_max_abs min": min(j) if j else None,
            "jitter_max_abs max": max(j) if j else None,
            "jitter_max_abs mean": statistics.fmean(j) if j else None,
            "jitter_max_abs median": statistics.median(j) if j else None,
            "MATCHING_pass %": self.rate(self.matching),
            "missing matches": self.missing,
        }


def evaluate(rows):
    """Returns (per channel/frequency rows, global rows) as lists of dicts."""
    groups = defaultdict(Group)
    totals = defaultdict(Group)
    for line, row in enumerate(rows, start=2):
        channel = row[COL_CHANNEL].strip()
        frequency = row[COL_FREQUENCY].strip()
        for group in (groups[(channel, frequency)], totals[(ALL, frequency)], totals[(ALL, ALL)]):
            group.add(row, line)

    def to_rows(source):
        result = []
        for (channel, frequency) in sorted(source, key=lambda k: (sort_key(k[0]), sort_key(k[1]))):
            result.append({"channel": channel, "frequency Hz": frequency, **source[(channel, frequency)].summary()})
        return result

    return to_rows(groups), to_rows(totals)


def fmt(value, precision=4):
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.{precision}f}"
    return str(value)


def format_value(column, value):
    return fmt(value, 1) if column.endswith("%") else fmt(value)


def print_table(title, rows, out=sys.stdout):
    header = ("channel", "freq Hz", "signals", "TXRX %", "jit min", "jit max", "jit mean", "jit median",
              "MATCH %", "missing")
    cells = [[format_value(c, r[c]) for c in SUMMARY_COLUMNS] for r in rows]
    widths = [max(len(h), *(len(c[i]) for c in cells)) if cells else len(h) for i, h in enumerate(header)]
    print(f"== {title} ==", file=out)
    print("  ".join(h.rjust(w) for h, w in zip(header, widths, strict=True)), file=out)
    print("  ".join("-" * w for w in widths), file=out)
    for c in cells:
        print("  ".join(v.rjust(w) for v, w in zip(c, widths, strict=True)), file=out)
    print(file=out)


def write_csv(path, rows, delimiter):
    with open(path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=SUMMARY_COLUMNS, delimiter=delimiter)
        writer.writeheader()
        for r in rows:
            writer.writerow({c: ("" if r[c] is None else r[c]) for c in SUMMARY_COLUMNS})


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("results", type=Path, help="test result CSV file")
    parser.add_argument("-o", "--output", type=Path, help="write the summary as CSV file")
    parser.add_argument("-d", "--delimiter", help="delimiter of the input file (default: auto detect)")
    args = parser.parse_args(argv)

    try:
        rows = read_rows(args.results, args.delimiter)
        per_group, totals = evaluate(rows)
    except (OSError, ValueError, csv.Error) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    print(f"{args.results}: {len(rows)} signals\n")
    print_table("per channel and frequency", per_group)
    print_table("global (all channels)", totals)

    if args.output:
        write_csv(args.output, per_group + totals, args.delimiter or ";")
        print(f"summary written to {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
