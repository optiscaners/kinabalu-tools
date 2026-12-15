#!/usr/bin/env python3
"""Run one performance / timestamp test session and collect its results.

  run_perf_test <port> <box> <config.json> <profile> <file.trc> <result_dir> <seq_signal>

Steps:
  1. create <result_dir>; if it is not empty, ask before the output files of an
     earlier run (serial-*.log, can_send_trc.log, core0_load.csv, <seq_signal>.csv,
     run_perf_test.json) are deleted and written again (--force: do not ask);
  2. start serial_log_with_ts on <port> in the background, log file in <result_dir>;
  3. wait --pre seconds (Core0 idle reference), then replay <file.trc> with
     can_send_trc -c <config.json> <profile> <file.trc>; its output goes to
     can_send_trc.log, the send start / stop time (t0 / t1, UTC) is taken from it;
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
  8. run_perf_test.json: arguments, sub command lines, t0 / t1 and the result files.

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
CAN_LOG_NAME = "can_send_trc.log"
CORE0_NAME = "core0_load.csv"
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
    names = {SUMMARY_NAME, CAN_LOG_NAME, CORE0_NAME, f"{safe_name(seq_signal)}.csv"}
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

def send_trc(config, profile, trc, log_path, commands):
    """Run can_send_trc, write its output to log_path. Returns (t0, t1) as ISO UTC or None."""
    cmd = [sys.executable, "-u", "-m", "k6u.can.can_send_trc", "-c", str(config), profile, str(trc)]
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
    ap.add_argument("--no-blf", action="store_true", help="skip the BLF download")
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
                         commands)
        summary["files"]["can_send_trc"] = CAN_LOG_NAME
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
            else:
                summary["errors"].append(f"BLF: no file near the trigger time within {args.blf_wait:g} s")
                log("ERROR: " + summary["errors"][-1])
        except KeyboardInterrupt:
            summary["errors"].append("BLF download aborted by user")
            log("BLF download aborted")
        except Exception as e:
            summary["errors"].append(f"BLF download: {e}")
            log(f"ERROR: BLF download: {e}")

    summary["finished"] = datetime.now(UTC).isoformat(timespec="seconds")
    save_summary()
    log(f"done -> {result_dir}" + (f" ({len(summary['errors'])} errors)" if summary["errors"] else ""))
    return 1 if summary["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
