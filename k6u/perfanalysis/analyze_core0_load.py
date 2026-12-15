#!/usr/bin/env python3
"""Core0 load summary for box logs written by serial_log_with_ts.

For every serial log found (serial-*.log / serial_*.log, searched recursively):
  * box, id and version are taken from the first line of the log
    ("# serial_log_with_ts: box=... version=... id=...");
  * duration = time between the first and the last time stamped line;
  * analyze_serial_log (k6u.tools.analyze_serial_log of the same installation) is run
    on the log; from its data lines (lines without "#") the first value after the name
    "Core0DebugCount" is collected;
  * every value is assigned to the state of the last CAN sum line before it
    ("<ts>, CAN, <nbframes>, ..."): idle if <nbframes> == 0 (or no CAN line yet),
    active if <nbframes> > 0;
  * min / mean / max are printed per state: two lines per log file (idle, active),
    "n/a" if a state has no values.
"""

import argparse
import re
import statistics
import subprocess
import sys
from datetime import datetime
from pathlib import Path

LOG_PATTERNS = ("serial-*.log", "serial_*.log")
TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?)")
HDR_RE = re.compile(r"(\w+)=(\S+)")
COUNTER = "Core0DebugCount"
CAN_SUM = "CAN"  # analyze_serial_log sum line of all CAN counters
STATES = ("idle", "active")
NA = "n/a"
ANALYZE_SERIAL_LOG = "k6u.tools.analyze_serial_log"


def find_logs(paths):
    logs = []
    for p in paths:
        p = Path(p)
        if p.is_file():
            logs.append(p)
        elif p.is_dir():
            for pat in LOG_PATTERNS:
                logs.extend(p.rglob(pat))
        else:
            print(f"warning: {p} not found", file=sys.stderr)
    return sorted(set(logs))


def log_info(path):
    """Return (header dict, duration in s) from the raw log."""
    header, first_ts, last_ts = {}, None, None
    with open(path, encoding="utf-8", errors="replace") as f:
        for i, line in enumerate(f):
            if i == 0:
                header = dict(HDR_RE.findall(line.split("serial_log_with_ts:", 1)[-1]))
            m = TS_RE.match(line)
            if m:
                ts = datetime.fromisoformat(m.group(1))
                if first_ts is None:
                    first_ts = ts
                last_ts = ts
    duration = (last_ts - first_ts).total_seconds() if first_ts else float("nan")
    return header, duration


def core0_values(path):
    """Return {"idle": [...], "active": [...]} with the Core0DebugCount values per CAN state."""
    cmd = [sys.executable, "-m", ANALYZE_SERIAL_LOG, str(path)]
    out = subprocess.run(cmd, capture_output=True, text=True, check=True).stdout
    values = {state: [] for state in STATES}
    state = "idle"
    for line in out.splitlines():
        if "#" in line:
            continue
        cols = [c.strip() for c in line.split(",")]
        if len(cols) < 3 or cols[1] not in (CAN_SUM, COUNTER):
            continue
        try:
            value = float(cols[2])
        except ValueError:
            continue
        if cols[1] == CAN_SUM:
            state = "active" if value > 0 else "idle"
        else:
            values[state].append(value)
    return values


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="*", default=["."], help="log files or directories (default: .)")
    ap.add_argument("-d", "--sep", default=", ", help="column separator (default: ', ')")
    ap.add_argument("--no-header", action="store_true", help="do not print the column header line")
    args = ap.parse_args()

    logs = find_logs(args.paths)
    if not logs:
        sys.exit("no serial logs found")

    sep = args.sep
    if not args.no_header:
        print(sep.join(["box", "id", "version", "duration_s", "state",
                        "core0_min", "core0_mean", "core0_max", "file"]))
    for log in logs:
        header, duration = log_info(log)
        try:
            values = core0_values(log)
        except (OSError, subprocess.CalledProcessError) as e:
            print(f"warning: analyze_serial_log failed for {log}: {e}", file=sys.stderr)
            values = {}
        info = [header.get("box", "?"), header.get("id", "?"), header.get("version", "?"), f"{duration:.1f}"]
        for state in STATES:
            vals = values.get(state)
            if vals:
                stats = [f"{min(vals):.1f}", f"{statistics.mean(vals):.1f}", f"{max(vals):.1f}"]
            else:
                stats = [NA] * 3
            print(sep.join([*info, state, *stats, str(log)]))


if __name__ == "__main__":
    main()
