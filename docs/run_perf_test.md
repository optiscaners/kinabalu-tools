# run_perf_test

Runs one performance / timestamp test session and collects its results in one folder:
serial log of the box, CAN replay, Core0 load, the sequence counter signals from MongoDB and the BLF
file the box uploaded.

## Usage

```sh
run_perf_test <port> <box> <config.json> <profile> <file.trc> <result_dir> <seq_signal>
              [--pre <s>] [--post <s>] [--mongo-wait <s>] [--mongo-poll <s>] [--no-mongo]
              [--no-blf] [--blf-wait <s>] [--blf-poll <s>] [--blf-window <s>] [-f]
run_perf_test --protocol <result_dir>
```

`--protocol <result_dir>` runs [ts_timing](ts_timing.md) again (if the signal CSV is there) and
writes the test protocol `run_perf_test.md` again from the files of an earlier run (see below).
Use it to add the time series timing to results of older versions. Run it from the folder the test was started in, so the relative TRC
path in `run_perf_test.json` is found.

| Argument | Meaning |
|---|---|
| `<port>` | Serial port of the box, e.g. `COM6` |
| `<box>` | Box serial number, e.g. `990000002001` (MongoDB collection `<box>_data`) |
| `<config.json>` | [can_send_trc](can_send_trc.md) config file |
| `<profile>` | can_send_trc profile name |
| `<file.trc>` | TRC file to replay, e.g. `TsTest_T8.trc` |
| `<result_dir>` | Result folder; created if new. If it holds output files of an earlier run, they are listed and you are asked before they are deleted and written again (see `-f`). Other files are kept. |
| `<seq_signal>` | Sequence counter signal name regex for [mongo_signals](mongo_signals.md), e.g. `TS_T2_Seq` (selects `TS_T2_Seq_C02` … `TS_T2_Seq_C20`) |

| Option | Meaning |
|---|---|
| `--pre <s>` | Serial log time before sending (Core0 idle reference), default 10 s |
| `--post <s>` | Serial log time after sending, default 10 s |
| `--baudrate <n>` | Serial baud rate, default 115200 |
| `--mongo-wait <s>` | Max. wait until the session data has arrived in MongoDB, default 600 s |
| `--mongo-poll <s>` | MongoDB check interval, default 15 s |
| `--no-mongo` | Skip the MongoDB export |
| `--db`, `--uri`, `-c`, `--connection` | MongoDB settings, as in [mongo_signals](mongo_signals.md) |
| `--no-blf` | Skip the BLF download and blf_timing |
| `--blf-host <login>` | ssh login of the BLF server, default `agriesi@estino4` |
| `--blf-dir <dir>` | BLF folder on the server, default `/home/agriesi/local-edge-fetch-compose/blf/fwtest` |
| `--blf-wait <s>` | Max. wait until the BLF file is on the server, default 600 s |
| `--blf-poll <s>` | BLF server check interval, default 30 s |
| `--blf-window <s>` | Max. distance between the time in the BLF name and the trigger time, default 120 s |
| `-f`, `--force` | Overwrite output files of an earlier run without asking |

## Steps

1. Create `<result_dir>` (or clear the output files of an earlier run, after asking).
2. Start [serial_log_with_ts](serial_log_with_ts.md) on `<port>` in the background. The log file
   (`serial-<box>-<version>-<time>.log`) is written to `<result_dir>`.
3. Wait `--pre` seconds, then run `can_send_trc -c <config.json> --tx-log can_send_trc_tx.csv
   <profile> <file.trc>`. Its output goes to `can_send_trc.log`, the PC transmit time of every frame
   to `can_send_trc_tx.csv`. The send start and stop time (t0 / t1, UTC) are taken from its line
   `real duration: … t0: … t1: …` (first start, last stop if several replays).
4. Wait `--post` seconds and stop the serial log.
5. Run [analyze_core0_load](analyze_core0_load.md) on the serial log → `core0_load.csv`.
6. Wait until MongoDB has data at or after t1 (the box uploads with a delay), then
   `mongo_signals -s <seq_signal> --from t0 --to t1` → `<seq_signal>.csv`.
7. Download the BLF file of the session (see below) → `<box>--YYYY_mm_dd--HH_MM_SS--*.blf`.
8. Run [blf_timing](blf_timing.md) on the BLF with `--trc <file.trc>` → `blf_timing.txt` (report),
   `blf_timing.json` (metrics).
9. Write `run_perf_test.json`: arguments, sub command lines, t0 / t1, result files, errors and the
   `blf_timing` summary (headline, spread, |d| p99 per group, interval error, lost frames).
10. Run [ts_timing](ts_timing.md) on `<seq_signal>.csv`, `can_send_trc_tx.csv` and the BLF →
    `ts_timing.txt` (report), `ts_timing.json` (metrics), `ts_timing.svg` (drawing of the TX / RX
    time differences); the summary goes to `run_perf_test.json`.
11. Write the test protocol `run_perf_test.md` (see below). It is written again every time
    `run_perf_test.json` is updated, so an aborted run also has a protocol.

Each sub command line is printed before it runs (`$ …`) and recorded under `commands` in
`run_perf_test.json`. serial_log_with_ts runs in-process; its line shows the equivalent call.
Passwords in a `--uri` are shown as `***`.

Exit code 1 if any step failed; the errors are listed in `run_perf_test.json`.
Ctrl-C stops the replay and the serial log; the results collected so far are kept.

## Result folder

| File | Content |
|---|---|
| `serial-<box>-<version>-<time>.log` | Box serial log with PC time stamps |
| `can_send_trc.log` | Output of can_send_trc, including the progress lines |
| `can_send_trc_tx.csv` | PC transmit time of every frame ([can_send_trc](can_send_trc.md) `--tx-log`) |
| `core0_load.csv` | Core0 load, CAN idle and active (analyze_core0_load) |
| `<seq_signal>.csv` | Sequence counter signals of all channels between t0 and t1 (mongo_signals) |
| `<box>--…--standardcantrace.blf` | BLF file of the box with the trigger frame |
| `blf_timing.txt`, `blf_timing.json` | Timestamp accuracy from the BLF ([blf_timing](blf_timing.md)) |
| `ts_timing.txt`, `ts_timing.json`, `ts_timing.svg` | Time series timing and its drawing ([ts_timing](ts_timing.md)) |
| `run_perf_test.json` | Arguments, sub command lines, send times, file list, errors |
| `run_perf_test.md` | Test protocol (Markdown), see below |

## Test protocol

`run_perf_test.md` sums up the run for reading and for copying into reports:

- Overview: result (OK / FAILED with the number of errors), box, firmware version (from the serial
  log name), TRC file and its `Generated by` header line, CAN config and profile, start and end time.
- Errors.
- CAN replay: t0, t1, duration, serial log time before and after sending.
- Trigger and BLF: BLF file, time in its name, trigger time on the PC and in the BLF, box − PC offset.
- Timestamp accuracy: the `blf_timing` headline, frames, covered time, lost frames, |d| p99 per
  group, spread S and interval error e, and the full `blf_timing.txt` report (collapsed).
- Time series timing: the `ts_timing` headline, records, record interval, stale values, box − PC
  offset, latency and jitter of L_rx and L_tx (also per channel group), the sender figure, the
  drawing `ts_timing.svg` and the full `ts_timing.txt` report (collapsed).
- Core0 load: idle and active rows from `core0_load.csv`.
- Files: links to all result files.
- Commands: all sub command lines and the options.

## BLF download

The box uploads a BLF file after the trigger frame. The server keeps it in
`<blf-dir>/<box>/YYYY_mm_dd/<box>--YYYY_mm_dd--HH_MM_SS--standardcantrace.blf`.
The date and time in the name are UTC and are the stop time of the file (time of its last frame).

1. Trigger time: t0 plus the offset of the trigger frame in the TRC. The trigger frame is the
   first frame after a comment line containing `Trigger frame` (written by `tstrc.py`). Without a
   trigger frame, t1 is used.
2. `ssh <blf-host> ls` lists the BLF files of the day folders around the trigger time.
3. The file whose name time is closest to the trigger time (within `--blf-window`) is copied
   with `scp` into the result folder.
4. With a trigger frame, the BLF must contain its ID. Otherwise it is deleted and the next
   closest file is tried.
5. If no matching file is there yet, the server is checked again every `--blf-poll` seconds,
   until `--blf-wait`. The upload takes a few minutes.

`run_perf_test.json` gets a `blf` entry: file, remote path, name time, PC trigger time and, from
the BLF, the box trigger time and `trigger_box_minus_pc_s`. The last value is the time offset
between box and PC plus the send latency.

ssh and scp must log in without a password (key, `BatchMode=yes`).

## Notes

- t0 / t1 are PC times. The MongoDB `Tm` values are box times (UTC, 10 ms resolution). A clock
  offset between PC and box shifts the exported window.
- More results (timestamp spread, lost frames, …) will be added.

## Example

```text
> run_perf_test COM6 990000002001 cansendtrc_tstest.json t8 timestamping-v01\trc\TsTest_T8.trc results\T8-0.2.1 TS_T2_Seq
```
