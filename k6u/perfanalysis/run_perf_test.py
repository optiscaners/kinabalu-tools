#!/usr/bin/env python3
"""Run one performance / timestamp test session and collect its results.

  run_perf_test <port> <box> <config.json> <profile> <file.trc> <result_dir> <seq_signal>

Steps:
  1. create <result_dir>; if it is not empty, ask before the output files of an
     earlier run (serial-*.log, can_send_trc.log, core0_load.csv, <seq_signal>.csv,
     run_perf_test.json) are deleted and written again (--force: do not ask);
  2. start serial_log_with_ts on <port> in the background, log file in <result_dir>;
  3. wait --pre seconds (Core0 idle reference), then replay <file.trc> with
     can_send_trc -c <config.json> --tx-log can_send_trc_tx.csv <profile> <file.trc>;
     its output goes to can_send_trc.log, the send start / stop time (t0 / t1, UTC)
     is taken from it, the PC transmit time of every frame goes to can_send_trc_tx.csv;
  4. wait --post seconds, stop the serial log;
  5. analyze_core0_load on the serial log -> core0_load.csv;
  6. wait until the box data up to t1 has arrived in MongoDB (--mongo-wait), then
     mongo_signals -s <seq_signal> --from t0 --to t1 -> <seq_signal>.csv;
  7. download the BLF file of the session from the server (--blf-host, --blf-dir):
     <blf-dir>/<box>/YYYY_mm_dd/<box>--YYYY_mm_dd--HH_MM_SS--*.blf, the time in
     the name (UTC) closest to the trigger time. The trigger time is t0 plus the
     offset of the trigger frame in the TRC (comment "; Trigger frame ..."),
     else t1. With a trigger frame the BLF must contain its id, otherwise the next
     closest file is tried; the server is polled until --blf-wait;
  8. blf_timing on the BLF (--trc <file.trc> for the back-to-back frames)
     -> blf_timing.txt (report), blf_timing.json (metrics);
  9. ts_timing on <seq_signal>.csv, can_send_trc_tx.csv and the BLF: time series record
     time Tm against the receive time (BLF) and the transmit time (PC) of the frame the
     value comes from -> ts_timing.txt (report), ts_timing.json (metrics),
     ts_timing.svg (drawing of the TX / RX time differences);
     run_perf_test.json: arguments, sub command lines, t0 / t1, the result files and
     the blf_timing and ts_timing headlines;
 10. run_perf_test.md: test protocol (Markdown) from run_perf_test.json and the result
     files, written again with every update of run_perf_test.json.

  run_perf_test --protocol <result_dir>
runs ts_timing again (if <seq_signal>.csv is there) and writes run_perf_test.md again
from the files of an earlier run.

Every sub command line is printed before it runs (prefix "$").

<seq_signal> is a signal name regex for mongo_signals, e.g. TS_T2_Seq selects
TS_T2_Seq_C02 ... TS_T2_Seq_C20.
"""

import argparse
import json
import re
import shlex
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import can

from k6u.perfanalysis import mongo_signals
from k6u.tools import serial_log_with_ts

SEND_TIMES_RE = re.compile(r"real duration: .* t0: (\S+) t1: (\S+)")
PROGRESS_PREFIX = "Total "  # can_send_trc progress lines, only written to the log
SUMMARY_NAME = "run_perf_test.json"
PROTOCOL_NAME = "run_perf_test.md"
CAN_LOG_NAME = "can_send_trc.log"
TX_LOG_NAME = "can_send_trc_tx.csv"
TS_TIMING_TXT = "ts_timing.txt"
TS_TIMING_JSON = "ts_timing.json"
TS_TIMING_SVG = "ts_timing.svg"
CORE0_NAME = "core0_load.csv"
BLF_TIMING_TXT = "blf_timing.txt"
BLF_TIMING_JSON = "blf_timing.json"
BLF_HOST = "agriesi@estino4"
BLF_DIR = "/home/agriesi/local-edge-fetch-compose/blf/fwtest"
BLF_NAME_RE = re.compile(r"--(\d{4}_\d{2}_\d{2})--(\d{2}_\d{2}_\d{2})--[^/]*\.blf$")
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=15"]


def log(msg):
    print(f"{datetime.now():%H:%M:%S} {msg}", flush=True)


def safe_name(text):
    return re.sub(r"[^\w.-]", "_", text)


def hide_password(text):
    """mongodb://user:secret@host -> mongodb://user:***@host"""
    return re.sub(r"(://[^:/@\s]+:)[^@\s]+@", r"\1***@", text)


def module_cmd(module, *args):
    return [sys.executable, "-m", module, *map(str, args)]


def show_cmd(cmd, commands, note=""):
    """Print a sub command line and record it for the summary."""
    line = hide_password(subprocess.list2cmdline([str(c) for c in cmd]))
    commands.append(line + (f"  # {note}" if note else ""))
    print(f"  $ {line}" + (f"   ({note})" if note else ""), flush=True)


# -----------------------------------------------------------------------------
# Result folder
# -----------------------------------------------------------------------------

def output_files(result_dir, seq_signal):
    """Files of an earlier run in result_dir that this run writes again."""
    names = {SUMMARY_NAME, PROTOCOL_NAME, CAN_LOG_NAME, TX_LOG_NAME, TS_TIMING_TXT, TS_TIMING_JSON, TS_TIMING_SVG, CORE0_NAME, BLF_TIMING_TXT, BLF_TIMING_JSON, f"{safe_name(seq_signal)}.csv"}
    return sorted(p for p in result_dir.iterdir()
                  if p.is_file() and (p.name in names or re.fullmatch(r"serial[-_].*\.log", p.name)
                                      or p.suffix.lower() == ".blf"))


def ask_yes_no(question):
    try:
        return input(f"{question} [y/N] ").strip().lower() in ("y", "yes", "j", "ja")
    except EOFError:
        return False


def prepare_result_dir(result_dir, seq_signal, force):
    """Create result_dir; delete the output files of an earlier run after asking."""
    if result_dir.exists() and any(result_dir.iterdir()):
        old = output_files(result_dir, seq_signal)
        if old:
            print(f"Result folder {result_dir} contains output files of an earlier run:")
            for p in old:
                print(f"  {p.name}")
            if not force and not ask_yes_no("Overwrite them?"):
                sys.exit("aborted, nothing changed (use --force to overwrite without asking)")
            for p in old:
                p.unlink()
        else:
            print(f"Result folder {result_dir} is not empty; no output files are overwritten.")
    result_dir.mkdir(parents=True, exist_ok=True)


# -----------------------------------------------------------------------------
# Serial log
# -----------------------------------------------------------------------------

class SerialLogger:
    """serial_log_with_ts in a background thread, stopped by stop()."""

    def __init__(self, port, result_dir, baudrate):
        self.stop_event = threading.Event()
        self.log_path = None
        self.error = None
        self.result_dir = result_dir
        self.thread = threading.Thread(target=self._run, args=(port, baudrate), daemon=True)

    def _run(self, port, baudrate):
        try:
            self.log_path = serial_log_with_ts.log_serial(port, baudrate, log_dir=str(self.result_dir),
                                                          stop=self.stop_event, echo=False)
        except Exception as e:  # port busy, box not connected, ...
            self.error = e

    def start(self, timeout=30.0):
        """Start and wait until the log file exists (after the box query)."""
        self.thread.start()
        t_end = time.time() + timeout
        while time.time() < t_end:
            if self.error or not self.thread.is_alive():
                raise RuntimeError(f"serial_log_with_ts stopped: {self.error}")
            if list(self.result_dir.glob("serial-*.log")):
                return
            time.sleep(0.2)
        raise RuntimeError(f"serial_log_with_ts: no log file after {timeout:g} s")

    def stop(self):
        self.stop_event.set()
        self.thread.join(timeout=10)
        if self.log_path is None:
            logs = sorted(self.result_dir.glob("serial-*.log"))
            self.log_path = str(logs[-1]) if logs else None
        return self.log_path


def wait(seconds, logger, what):
    if seconds > 0:
        log(f"{what}: waiting {seconds:g} s")
    t_end = time.time() + seconds
    while time.time() < t_end:
        if not logger.thread.is_alive():
            raise RuntimeError(f"serial_log_with_ts stopped: {logger.error}")
        time.sleep(min(0.5, max(0.0, t_end - time.time())))


# -----------------------------------------------------------------------------
# CAN replay
# -----------------------------------------------------------------------------

def send_trc(config, profile, trc, log_path, tx_log_path, commands):
    """Run can_send_trc, write its output to log_path and the transmit times to tx_log_path.
    Returns (t0, t1) as ISO UTC or None."""
    cmd = [sys.executable, "-u", "-m", "k6u.can.can_send_trc", "-c", str(config), "--tx-log", str(tx_log_path),
           profile, str(trc)]
    show_cmd(cmd, commands, f"output -> {log_path.name}")
    t0 = t1 = None
    with open(log_path, "w", encoding="utf-8") as f:
        f.write(f"# {subprocess.list2cmdline(cmd)}\n")
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                encoding="utf-8", errors="replace")
        try:
            for line in proc.stdout:  # universal newlines: "\r" progress updates are lines, too
                f.write(line)
                text = line.rstrip()
                if not text.startswith(PROGRESS_PREFIX):
                    print(f"  | {text}", flush=True)
                m = SEND_TIMES_RE.search(text)
                if m:
                    t0 = t0 or m.group(1)  # first replay start, last replay end
                    t1 = m.group(2)
            proc.wait()
        except KeyboardInterrupt:
            proc.terminate()
            proc.wait()
            raise
    return (t0, t1) if t0 and t1 else None


# -----------------------------------------------------------------------------
# MongoDB
# -----------------------------------------------------------------------------

def wait_for_mongo(args, t1, timeout, poll):
    """Wait until the collection has a document at or after t1 (upload of the session done)."""
    col = mongo_signals.get_collection(args.box, args.db, args.uri, args.connection)
    tm1 = datetime.fromisoformat(t1).timestamp()
    t_end = time.time() + timeout
    while True:
        if col.find_one({mongo_signals.TIME_FIELD: {"$gte": tm1}}, {"_id": 1}):
            return True
        if time.time() >= t_end:
            return False
        log(f"MongoDB: no data after {t1} yet, next check in {poll:g} s")
        time.sleep(poll)


def export_signals(args, t0, t1, out_path, commands):
    opts = ["-s", args.seq_signal, "--box", args.box, "--db", args.db, "--from", t0, "--to", t1,
            "-o", out_path, "-c", args.connection]
    if args.uri:
        opts += ["--uri", args.uri]
    cmd = module_cmd("k6u.perfanalysis.mongo_signals", *opts)
    show_cmd(cmd, commands)
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"mongo_signals failed: {r.stderr.strip()}")
    return r.stderr.strip()


# -----------------------------------------------------------------------------
# BLF download
# -----------------------------------------------------------------------------

def trc_trigger(trc):
    """(offset of the trigger frame after the first frame in s, trigger id) or None.

    The trigger frame is the first frame after a comment line containing "Trigger frame" (tstrc.py).
    """
    first = None
    marked = False
    with open(trc, encoding="ascii", errors="replace") as f:
        for line in f:
            if line.startswith(";"):
                marked = marked or "trigger frame" in line.lower()
                continue
            parts = line.split()
            if len(parts) < 5:
                continue
            t_ms = float(parts[1])
            first = t_ms if first is None else first
            if marked:
                return (t_ms - first) / 1000.0, int(parts[4], 16)
    return None


def blf_name_time(path):
    m = BLF_NAME_RE.search(path)
    if not m:
        return None
    return datetime.strptime(f"{m.group(1)} {m.group(2)}", "%Y_%m_%d %H_%M_%S").replace(tzinfo=UTC)


def list_blf(args, t_ref, commands, show):
    """Remote BLF paths in the day folders around t_ref (UTC)."""
    days = sorted({(t_ref + timedelta(seconds=s)).strftime("%Y_%m_%d") for s in (-args.blf_window, 0, args.blf_window)})
    dirs = [f"{args.blf_dir}/{args.box}/{d}" for d in days]
    remote = "ls -1 " + " ".join(shlex.quote(d) + "/*.blf" for d in dirs) + " 2>/dev/null; true"
    cmd = ["ssh", *SSH_OPTS, args.blf_host, remote]
    if show:
        show_cmd(cmd, commands)
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise RuntimeError(f"ssh {args.blf_host} failed: {r.stderr.strip()}")
    return [p.strip() for p in r.stdout.splitlines() if p.strip()]


def blf_trigger_time(path, trigger_id):
    """Time stamp (UTC) of the first trigger frame in the BLF, or None."""
    with can.BLFReader(str(path)) as reader:
        for msg in reader:
            if msg.arbitration_id == trigger_id:
                return datetime.fromtimestamp(msg.timestamp, UTC)
    return None


def fetch_blf(args, t_trigger, trigger_id, result_dir, commands):
    """Download the BLF closest to t_trigger. Returns a dict for the summary or None."""
    t_end = time.time() + args.blf_wait
    tried = set()
    first = True
    while True:
        paths = list_blf(args, t_trigger, commands, first)
        first = False
        cands = sorted((abs((t - t_trigger).total_seconds()), p, t)
                       for p in paths if (t := blf_name_time(p)) is not None)
        for dist, path, t_name in cands:
            if dist > args.blf_window or path in tried:
                continue
            tried.add(path)
            local = result_dir / path.rsplit("/", 1)[-1]
            cmd = ["scp", "-q", *SSH_OPTS, f"{args.blf_host}:{path}", str(local)]
            show_cmd(cmd, commands)
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
            if r.returncode != 0:
                raise RuntimeError(f"scp failed: {r.stderr.strip()}")
            info = {"file": local.name, "remote": f"{args.blf_host}:{path}",
                    "name_time": t_name.isoformat(), "trigger_pc": t_trigger.isoformat(timespec="milliseconds"),
                    "name_minus_trigger_s": round((t_name - t_trigger).total_seconds(), 3)}
            if trigger_id is None:
                return info
            t_box = blf_trigger_time(local, trigger_id)
            if t_box is not None:
                info["trigger_box"] = t_box.isoformat(timespec="milliseconds")
                info["trigger_box_minus_pc_s"] = round((t_box - t_trigger).total_seconds(), 3)
                return info
            log(f"BLF {local.name}: no trigger frame 0x{trigger_id:X}, removed")
            local.unlink()
        if time.time() >= t_end:
            return None
        log(f"BLF: no matching file yet, next check in {args.blf_poll:g} s")
        time.sleep(args.blf_poll)


def run_blf_timing(blf, trc, result_dir, commands):
    """blf_timing on the downloaded BLF. Returns the summary part of its results."""
    cmd = module_cmd("k6u.perfanalysis.blf_timing", blf, "--trc", trc, "-o", result_dir / BLF_TIMING_JSON)
    show_cmd(cmd, commands, f"output -> {BLF_TIMING_TXT}, {BLF_TIMING_JSON}")
    r = subprocess.run(cmd, capture_output=True, text=True)
    (result_dir / BLF_TIMING_TXT).write_text(r.stdout, encoding="utf-8")
    if r.returncode != 0:
        raise RuntimeError(f"blf_timing failed: {r.stderr.strip()}")
    with open(result_dir / BLF_TIMING_JSON, encoding="utf-8") as f:
        res = json.load(f)
    iv = res.get("interval") or {}
    return {"headline": res["headline"], "frames": res["frames"], "complete_frames": res["complete_frames"],
            "time_first": res["time_first"], "time_last": res["time_last"], "spread_us": res["spread_us"],
            "groups_deviation_p99_abs_us": {n: g["deviation_p99_abs_us"] for n, g in res["groups"].items()},
            "interval_error_us": iv.get("error_us"), "lost": sum(res["lost"].values())}


def run_ts_timing(result_dir, signals, tx_log, blf, trigger_id, offset, commands):
    """ts_timing on the time series export. Returns the summary part of its results."""
    opts = [result_dir / signals]
    if tx_log:
        opts += ["--tx", result_dir / tx_log]
    if blf:
        opts += ["--blf", result_dir / blf]
    if trigger_id is not None:
        opts += ["--trigger-id", f"0x{trigger_id:X}"]
    if offset is not None:
        opts += ["--offset", offset]
    cmd = module_cmd("k6u.perfanalysis.ts_timing", *opts, "-o", result_dir / TS_TIMING_JSON,
                     "--plot", result_dir / TS_TIMING_SVG)
    show_cmd(cmd, commands, f"output -> {TS_TIMING_TXT}, {TS_TIMING_JSON}, {TS_TIMING_SVG}")
    r = subprocess.run(cmd, capture_output=True, text=True)
    (result_dir / TS_TIMING_TXT).write_text(r.stdout, encoding="utf-8")
    if r.returncode != 0:
        raise RuntimeError(f"ts_timing failed: {r.stderr.strip()}")
    with open(result_dir / TS_TIMING_JSON, encoding="utf-8") as f:
        res = json.load(f)
    out = {"headline": res["headline"], "records": res["records"], "offset_s": res["offset_s"],
           "offset_source": res["offset_source"], "record_interval_ms": res["record_interval_ms"],
           "stale": sum(res["stale"].values()), "sender_ms": res.get("sender_ms"), "plot": res.get("plot")}
    for key in ("rx", "tx"):
        b = res.get(key)
        out[key] = {"latency_ms": b["latency_ms"], "jitter_ms": b["jitter_ms"], "not_found": b["not_found"],
                    "groups": b["groups"]} if b else None
    return out


# -----------------------------------------------------------------------------
# Protocol
# -----------------------------------------------------------------------------

SERIAL_LOG_RE = re.compile(r"serial-(?P<box>[^-]+)-(?P<version>.+)-(?P<time>\d{8}-\d{6})\.log$")


def md_cell(value):
    return "–" if value is None or value == "" else str(value).replace("|", "\\|")


def md_table(header, rows):
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(md_cell(c) for c in row) + " |" for row in rows]
    return lines


def fmt_time(iso):
    """ISO UTC -> 'YYYY-mm-dd HH:MM:SS.fff UTC'."""
    if not iso:
        return None
    t = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(UTC)
    return f"{t:%Y-%m-%d %H:%M:%S}.{t.microsecond // 1000:03d} UTC"


def trc_description(trc):
    """The 'Generated by ...' header line of a TRC file, or None."""
    try:
        with open(trc, encoding="ascii", errors="replace") as f:
            for line in f:
                if not line.startswith(";"):
                    break
                text = line.lstrip(";").strip()
                if text.lower().startswith("generated by"):
                    return text
    except OSError:
        pass
    return None


def read_csv_rows(path):
    try:
        with open(path, encoding="utf-8") as f:
            rows = [[c.strip() for c in line.split(",")] for line in f if line.strip()]
    except OSError:
        return None, []
    return (rows[0], rows[1:]) if rows else (None, [])


def stat_row(name, st, extra=None):
    st = st or {}
    return [name, st.get("n"), st.get("mean"), st.get("sd"), st.get("p50"), st.get("p99"), st.get("max"),
            st.get("p99_abs") if extra is None else extra]


def protocol_again(result_dir):
    """--protocol: run ts_timing again on the files of an earlier run, then write the protocol."""
    with open(result_dir / SUMMARY_NAME, encoding="utf-8") as f:
        summary = json.load(f)
    files = summary.setdefault("files", {})
    if files.get("signals") and (result_dir / files["signals"]).is_file():
        if (result_dir / TX_LOG_NAME).is_file():
            files["tx_log"] = TX_LOG_NAME
        blf_info = summary.get("blf") or {}
        trc = Path(summary.get("args", {}).get("trc", ""))
        trig = trc_trigger(trc) if trc.is_file() else None
        try:
            summary["ts_timing"] = run_ts_timing(
                result_dir, files["signals"], files.get("tx_log"), blf_info.get("file"),
                trig[1] if trig else None, blf_info.get("trigger_box_minus_pc_s"), [])
            files["ts_timing"] = [TS_TIMING_TXT, TS_TIMING_JSON] + (
                [TS_TIMING_SVG] if summary["ts_timing"].get("plot") else [])
        except Exception as e:
            log(f"ERROR: ts_timing: {e}")
        with open(result_dir / SUMMARY_NAME, "w", encoding="utf-8") as f:
            json.dump(summary, f, indent=2)
            f.write("\n")
    write_protocol(result_dir, summary)


def write_protocol(result_dir, summary=None):
    """Write run_perf_test.md from run_perf_test.json (or summary) and the result files."""
    result_dir = Path(result_dir)
    if summary is None:
        with open(result_dir / SUMMARY_NAME, encoding="utf-8") as f:
            summary = json.load(f)
    args = summary.get("args", {})
    files = summary.get("files", {})
    send = summary.get("send") or {}
    blf = summary.get("blf") or {}
    bt = summary.get("blf_timing") or {}
    errors = summary.get("errors", [])
    trc = Path(args.get("trc", ""))
    m = SERIAL_LOG_RE.search(files.get("serial_log", ""))
    finished = summary.get("finished")
    if errors:
        status = f"**FAILED** ({len(errors)} error{'s' if len(errors) > 1 else ''})"
    elif finished:
        status = "**OK**"
    else:
        status = "running"

    out = [f"# Test protocol: {trc.stem or 'run_perf_test'}", ""]
    out += md_table(["Item", "Value"], [
        ["Result", status],
        ["Box", args.get("box")],
        ["Firmware", m.group("version") if m else None],
        ["TRC file", f"`{trc.name}`" if trc.name else None],
        ["TRC content", trc_description(trc if trc.is_absolute() else Path.cwd() / trc)],
        ["CAN config / profile", f"`{Path(args.get('config', '')).name}` / `{args.get('profile')}`"],
        ["Sequence signal", f"`{args.get('seq_signal')}`"],
        ["Serial port", args.get("port")],
        ["Started", fmt_time(summary.get("started"))],
        ["Finished", fmt_time(finished)],
        ["Result folder", f"`{args.get('result_dir')}`"],
    ])

    out += ["", "## Errors", ""]
    out += [f"- {e}" for e in errors] if errors else ["None."]

    out += ["", "## CAN replay", ""]
    if send:
        dur = (datetime.fromisoformat(send["t1"]) - datetime.fromisoformat(send["t0"])).total_seconds()
        out += md_table(["Item", "Value"], [
            ["Send start t0 (PC)", fmt_time(send.get("t0"))],
            ["Send stop t1 (PC)", fmt_time(send.get("t1"))],
            ["Duration", f"{dur:.3f} s"],
            ["Serial log before / after sending", f"{args.get('pre')} s / {args.get('post')} s"],
        ])
    else:
        out += ["No send times (see errors)."]

    out += ["", "## Trigger and BLF", ""]
    if blf:
        out += md_table(["Item", "Value"], [
            ["BLF file", f"`{blf.get('file')}`"],
            ["Time in the BLF name", fmt_time(blf.get("name_time"))],
            ["Trigger sent (PC)", fmt_time(blf.get("trigger_pc"))],
            ["Trigger in the BLF (box)", fmt_time(blf.get("trigger_box"))],
            ["Box − PC at the trigger", f"{blf['trigger_box_minus_pc_s']:+.3f} s"
             if "trigger_box_minus_pc_s" in blf else None],
            ["BLF name − trigger (PC)", f"{blf['name_minus_trigger_s']:+.3f} s" if "name_minus_trigger_s" in blf else None],
        ])
    elif args.get("no_blf") == "True":
        out += ["Skipped (`--no-blf`)."]
    else:
        out += ["No BLF file (see errors)."]

    out += ["", "## Timestamp accuracy (blf_timing)", ""]
    if bt:
        out += [f"`{bt.get('headline')}`", ""]
        out += md_table(["Item", "Value"], [
            ["Frames (complete on all channels)", f"{bt.get('frames')} ({bt.get('complete_frames')})"],
            ["Covered time", f"{fmt_time(bt.get('time_first'))} … {fmt_time(bt.get('time_last'))}"],
            ["Lost frames", bt.get("lost")],
        ] + [[f"|d| p99 {g}",f"{v} µs"] for g, v in (bt.get("groups_deviation_p99_abs_us") or {}).items()])
        out += [""]
        out += md_table(["µs", "n", "mean", "sd", "p50", "p99", "max", "p99 \\|x\\|"], [
            stat_row("Spread S (all channels)", bt.get("spread_us")),
            stat_row("Interval error e", bt.get("interval_error_us")),
        ])
        report = result_dir / BLF_TIMING_TXT
        if report.is_file():
            out += ["", "<details><summary>Full blf_timing report</summary>", "", "```text",
                    report.read_text(encoding="utf-8").rstrip(), "```", "", "</details>"]
    else:
        out += ["Not available."]

    out += ["", "## Time series timing (ts_timing)", ""]
    tt = summary.get("ts_timing") or {}
    if tt:
        out += [f"`{tt.get('headline')}`", "",
                "L_rx = Tm − receive time of the frame in the BLF (box clock). "
                "L_tx = Tm − PC transmit time − box/PC offset. Jitter = L − median(L) per channel.", ""]
        off = tt.get("offset_s")
        ri = tt.get("record_interval_ms") or {}
        out += md_table(["Item", "Value"], [
            ["Time series records", tt.get("records")],
            ["Record interval p50 / sd / max", f"{ri.get('p50')} / {ri.get('sd')} / {ri.get('max')} ms" if ri else None],
            ["Stale values (counter unchanged)", tt.get("stale")],
            ["Box − PC offset", f"{off * 1e3:+.2f} ms ({tt.get('offset_source')})" if off is not None else None],
        ])
        rows = []
        for key, name in (("rx", "L_rx"), ("tx", "L_tx")):
            b = tt.get(key)
            if not b:
                continue
            rows.append(stat_row(f"{name} latency", b["latency_ms"]))
            rows.append(stat_row(f"{name} jitter", b["jitter_ms"]))
            for g, v in (b.get("groups") or {}).items():
                rows.append(stat_row(f"{name} jitter {g}", v["jitter_ms"]))
        if tt.get("sender_ms"):
            rows.append(stat_row("Sender (BLF rx − PC tx − offset)", tt["sender_ms"]))
        if rows:
            out += [""] + md_table(["ms", "n", "mean", "sd", "p50", "p99", "max", "p99 \\|x\\|"], rows)
        if tt.get("plot") and (result_dir / tt["plot"]).is_file():
            out += ["", f"![Time series timing: TX and RX]({tt['plot']})"]
        report = result_dir / TS_TIMING_TXT
        if report.is_file():
            out += ["", "<details><summary>Full ts_timing report</summary>", "", "```text",
                    report.read_text(encoding="utf-8").rstrip(), "```", "", "</details>"]
    else:
        out += ["Not available."]

    out += ["", "## Core0 load", ""]
    header, rows = read_csv_rows(result_dir / files.get("core0_load", CORE0_NAME))
    if header and rows:
        col = {name: i for i, name in enumerate(header)}
        keys = ["state", "duration_s", "core0_min", "core0_mean", "core0_max"]
        if all(k in col for k in keys):
            out += md_table(["State", "Duration s", "min %", "mean %", "max %"],
                            [[r[col[k]] if col[k] < len(r) else None for k in keys] for r in rows])
        else:
            out += md_table(header, rows)
    else:
        out += ["Not available."]

    out += ["", "## Files", ""]
    descriptions = {
        "serial_log": "Box serial log with PC time stamps",
        "can_send_trc": "Output of can_send_trc",
        "core0_load": "Core0 load (analyze_core0_load)",
        "signals": "Sequence counter signals from MongoDB (mongo_signals)",
        "blf": "BLF file of the box",
        "blf_timing": "Timestamp accuracy report and metrics (blf_timing)",
        "tx_log": "PC transmit time of every frame (can_send_trc --tx-log)",
        "ts_timing": "Time series timing report, metrics and drawing (ts_timing)",
    }
    file_rows = []
    for key, names in files.items():
        for name in names if isinstance(names, list) else [names]:
            file_rows.append([f"[{name}]({name.replace(' ', '%20')})", descriptions.get(key, key)])
    file_rows.append([f"[{SUMMARY_NAME}]({SUMMARY_NAME})", "Arguments, commands, times, results (machine readable)"])
    out += md_table(["File", "Content"], file_rows)

    out += ["", "## Commands", "", "```text"] + summary.get("commands", []) + ["```", ""]
    out += [f"Options: " + ", ".join(f"`{k}={v}`" for k, v in args.items()
                                       if k not in ("port", "box", "config", "profile", "trc", "result_dir",
                                                    "seq_signal")), ""]
    (result_dir / PROTOCOL_NAME).write_text("\n".join(out), encoding="utf-8")


# -----------------------------------------------------------------------------
# Main
# -----------------------------------------------------------------------------

def parse_args():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("port", help="serial port of the box, e.g. COM6")
    ap.add_argument("box", help="box serial number, e.g. 990000002001 (MongoDB collection <box>_data)")
    ap.add_argument("config", type=Path, help="can_send_trc config file (json)")
    ap.add_argument("profile", help="can_send_trc profile name")
    ap.add_argument("trc", type=Path, help="TRC file to replay")
    ap.add_argument("result_dir", type=Path, help="result folder (created)")
    ap.add_argument("seq_signal", help="sequence counter signal name regex for mongo_signals, e.g. TS_T2_Seq")
    ap.add_argument("--pre", type=float, default=10, help="serial log time before sending, s (default 10)")
    ap.add_argument("--post", type=float, default=10, help="serial log time after sending, s (default 10)")
    ap.add_argument("--baudrate", type=int, default=115200, help="serial baud rate (default 115200)")
    ap.add_argument("--mongo-wait", type=float, default=600,
                    help="max. wait for the session data in MongoDB, s (default 600)")
    ap.add_argument("--mongo-poll", type=float, default=15, help="MongoDB check interval, s (default 15)")
    ap.add_argument("--no-mongo", action="store_true", help="skip the MongoDB export")
    ap.add_argument("--db", default=mongo_signals.DEFAULT_DB, help="MongoDB database")
    ap.add_argument("--uri", help="MongoDB connection string (default: as mongo_signals)")
    ap.add_argument("-c", "--connection", default=mongo_signals.DEFAULT_CONNECTION,
                    help="VS Code MongoDB connection name part (default: as mongo_signals)")
    ap.add_argument("--no-blf", action="store_true", help="skip the BLF download (and blf_timing)")
    ap.add_argument("--blf-host", default=BLF_HOST, help=f"ssh login of the BLF server (default {BLF_HOST})")
    ap.add_argument("--blf-dir", default=BLF_DIR, help=f"BLF folder on the server (default {BLF_DIR})")
    ap.add_argument("--blf-wait", type=float, default=600,
                    help="max. wait for the BLF file on the server, s (default 600)")
    ap.add_argument("--blf-poll", type=float, default=30, help="BLF server check interval, s (default 30)")
    ap.add_argument("--blf-window", type=float, default=120,
                    help="max. distance between the BLF name time and the trigger time, s (default 120)")
    ap.add_argument("-f", "--force", action="store_true",
                    help="overwrite output files of an earlier run in the result folder without asking")
    return ap.parse_args()


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--protocol":
        protocol_again(Path(sys.argv[2]))
        print(Path(sys.argv[2]) / PROTOCOL_NAME)
        return 0
    args = parse_args()
    for p in (args.config, args.trc):
        if not p.is_file():
            sys.exit(f"ERROR: {p} not found")
    result_dir = args.result_dir.resolve()
    prepare_result_dir(result_dir, args.seq_signal, args.force)

    run_args = {k: hide_password(str(v)) for k, v in vars(args).items()} | {"result_dir": str(result_dir)}
    commands = []
    summary = {"tool": "run_perf_test", "started": datetime.now(UTC).isoformat(timespec="seconds"),
               "args": run_args, "commands": commands, "send": None, "files": {}, "errors": []}

    def save_summary():
        with open(result_dir / SUMMARY_NAME, "w", encoding="utf-8") as f:
            json.dump(summary, f, indent=2)
            f.write("\n")
        try:
            write_protocol(result_dir, summary)
        except Exception as e:  # the protocol must not stop the test
            log(f"ERROR: {PROTOCOL_NAME}: {e}")

    logger = SerialLogger(args.port, result_dir, args.baudrate)
    times = None
    try:
        log(f"serial log on {args.port} -> {result_dir}")
        show_cmd(["serial_log_with_ts", args.port, "-b", args.baudrate], commands,
                 f"in-process, log file in {result_dir}")
        logger.start()
        wait(args.pre, logger, "idle before sending")
        log(f"can_send_trc {args.profile} {args.trc.name}")
        times = send_trc(args.config.resolve(), args.profile, args.trc.resolve(), result_dir / CAN_LOG_NAME,
                         result_dir / TX_LOG_NAME, commands)
        summary["files"]["can_send_trc"] = CAN_LOG_NAME
        if (result_dir / TX_LOG_NAME).is_file():
            summary["files"]["tx_log"] = TX_LOG_NAME
        if times:
            summary["send"] = {"t0": times[0], "t1": times[1]}
            log(f"sent: t0 {times[0]}  t1 {times[1]}")
        else:
            summary["errors"].append(f"no send start / stop time in {CAN_LOG_NAME}")
            log(f"ERROR: no send start / stop time in {CAN_LOG_NAME}")
        wait(args.post, logger, "idle after sending")
    except KeyboardInterrupt:
        summary["errors"].append("aborted by user")
        log("aborted")
    except RuntimeError as e:
        summary["errors"].append(str(e))
        log(f"ERROR: {e}")
    finally:
        serial_log = logger.stop()
        if serial_log:
            summary["files"]["serial_log"] = Path(serial_log).name
        save_summary()

    if serial_log:
        log(f"Core0 load -> {CORE0_NAME}")
        cmd = module_cmd("k6u.perfanalysis.analyze_core0_load", serial_log)
        show_cmd(cmd, commands, f"output -> {CORE0_NAME}")
        r = subprocess.run(cmd, capture_output=True, text=True)
        (result_dir / CORE0_NAME).write_text(r.stdout, encoding="utf-8")
        summary["files"]["core0_load"] = CORE0_NAME
        if r.returncode != 0:
            summary["errors"].append(f"analyze_core0_load failed: {r.stderr.strip()}")
            log("ERROR: " + summary["errors"][-1])
        print(r.stdout, end="")

    if times and not args.no_mongo and not summary["errors"]:
        out = f"{safe_name(args.seq_signal)}.csv"
        try:
            log(f"MongoDB: waiting for the session data (max. {args.mongo_wait:g} s)")
            if not wait_for_mongo(args, times[1], args.mongo_wait, args.mongo_poll):
                summary["errors"].append(f"MongoDB: no data after t1 within {args.mongo_wait:g} s, export may be "
                                         "incomplete")
                log("WARNING: " + summary["errors"][-1])
            info = export_signals(args, times[0], times[1], result_dir / out, commands)
            summary["files"]["signals"] = out
            log(f"{info}")
        except KeyboardInterrupt:
            summary["errors"].append("MongoDB export aborted by user")
            log("MongoDB export aborted")
        except Exception as e:
            summary["errors"].append(f"MongoDB export: {e}")
            log(f"ERROR: MongoDB export: {e}")

    if times and not args.no_blf:
        trig = trc_trigger(args.trc)
        t0 = datetime.fromisoformat(times[0])
        if trig:
            t_trigger, trigger_id = t0 + timedelta(seconds=trig[0]), trig[1]
            log(f"BLF: trigger frame 0x{trigger_id:X} sent at about {t_trigger:%H:%M:%S.%f}"[:-3] + " UTC")
        else:
            t_trigger, trigger_id = datetime.fromisoformat(times[1]), None
            log("BLF: no trigger frame in the TRC, using t1")
        try:
            log(f"BLF: waiting for the file on {args.blf_host} (max. {args.blf_wait:g} s)")
            info = fetch_blf(args, t_trigger, trigger_id, result_dir, commands)
            if info:
                summary["files"]["blf"] = info["file"]
                summary["blf"] = info
                log(f"BLF -> {info['file']}" + (f" (box trigger - PC trigger: {info['trigger_box_minus_pc_s']:+.3f} s)"
                                               if "trigger_box_minus_pc_s" in info else ""))
                log(f"BLF timing -> {BLF_TIMING_TXT}")
                summary["blf_timing"] = run_blf_timing(result_dir / info["file"], args.trc.resolve(), result_dir,
                                                       commands)
                summary["files"]["blf_timing"] = [BLF_TIMING_TXT, BLF_TIMING_JSON]
                print((result_dir / BLF_TIMING_TXT).read_text(encoding="utf-8"), end="")
            else:
                summary["errors"].append(f"BLF: no file near the trigger time within {args.blf_wait:g} s")
                log("ERROR: " + summary["errors"][-1])
        except KeyboardInterrupt:
            summary["errors"].append("BLF download aborted by user")
            log("BLF download aborted")
        except Exception as e:
            summary["errors"].append(f"BLF: {e}")
            log(f"ERROR: BLF: {e}")

    if summary["files"].get("signals") and (result_dir / summary["files"]["signals"]).is_file():
        blf_info = summary.get("blf") or {}
        trig = trc_trigger(args.trc)
        try:
            log(f"time series timing -> {TS_TIMING_TXT}")
            summary["ts_timing"] = run_ts_timing(
                result_dir, summary["files"]["signals"], summary["files"].get("tx_log"), blf_info.get("file"),
                trig[1] if trig else None, blf_info.get("trigger_box_minus_pc_s"), commands)
            summary["files"]["ts_timing"] = [TS_TIMING_TXT, TS_TIMING_JSON] + (
                [TS_TIMING_SVG] if summary["ts_timing"].get("plot") else [])
            print((result_dir / TS_TIMING_TXT).read_text(encoding="utf-8"), end="")
        except Exception as e:
            summary["errors"].append(f"ts_timing: {e}")
            log(f"ERROR: ts_timing: {e}")

    summary["finished"] = datetime.now(UTC).isoformat(timespec="seconds")
    save_summary()
    log(f"protocol -> {result_dir / PROTOCOL_NAME}")
    log(f"done -> {result_dir}" + (f" ({len(summary['errors'])} errors)" if summary["errors"] else ""))
    return 1 if summary["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
