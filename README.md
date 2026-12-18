# kinabalu-tools

Python tools for CAN, LIN, signal lists and code generation.

Detailed documentation: [docs/](docs/index.md)

## Installation

```sh
uv pip install -e .
# with dev tools (pytest, ruff)
uv sync --group dev
```

Install directly from git (without a local clone):

```sh
# into the current environment
uv pip install git+https://github.com/optiscaners/kinabalu-tools.git
# a specific branch, tag or commit
uv pip install git+https://github.com/optiscaners/kinabalu-tools.git@main
# as isolated command line tools (commands available on PATH)
uv tool install git+https://github.com/optiscaners/kinabalu-tools.git
# or with plain pip
pip install git+https://github.com/optiscaners/kinabalu-tools.git
```

Requires Python >= 3.12. 

The CAN tools use a PEAK PCAN-USB adapter (`PCAN_USBBUS1`/`PCAN_USBBUS2`).

## Commands

### `can_send_trc`

Replays CAN trace files (`.trc`) with the timing recorded in the trace.

[... read more ...](docs/can_send_trc.md)

### `voice_to_can`

Sends a wave file as a sequence of CAN frames (4 samples per frame, mono 16-bit required).

[... read more ...](docs/voice_to_can.md)

### `raspi_can_relais`

Switches a relay board on a Raspberry Pi via GPIO: 24 CAN line relays (`CAN1` … `CAN24`) and
the supply terminals `KL15`/`KL30`; intended for interactive use (`python -i -m k6u.can.raspi_can_relais`).

[... read more ...](docs/raspi_can_relais.md)

### `firmware_duplicates`

Finds copies of reference source files (`.c`, `.cpp`, `.h`, `.hpp`) in a directory tree
and writes a Markdown report with the number of changed lines per copy.

[... read more ...](docs/firmware_duplicates.md)

### `box_status`

Monitors the online status of boxes via MQTT (`<topic>/<box>/Status/Connection`) in a
full-screen, htop-like terminal view. Also shows Id, firmware version and SMU reset counter
from the connection info message (`<topic>/<box>/Status/Connection/<date-string>`).

[... read more ...](docs/box_status.md)

### `task_monitor`

Decodes a task monitor dump (RAM or flash read of the ServiceTool) into the watchdog state and
log id call stack of every task; log ids can be resolved to names from the firmware sources.

[... read more ...](docs/task_monitor.md)

### `analyze_emmc`

Lists every file of the Edge2 box file system (eMMC) with size and modification date via the
serial port (OptiScan protocol, as the ServiceTool), plus totals per directory. With `--rm`
deletes files selected by wildcard patterns, with `--get` downloads all files into
`<BoxSerial>-<YYYYmmdd-HHMM>.zip`, with `--put` copies a local directory or zip file onto the box.

[... read more ...](docs/analyze_emmc.md)

### `analyze_serial_log`

Evaluates the `match =` counter lines of a box serial log (written by `serial_log_with_ts`) and
prints message and match rates per second for every CAN / LIN counter, plus CAN and LIN sums.

[... read more ...](docs/analyze_serial_log.md)

### `analyze_core0_load`

Runs `analyze_serial_log` on all box serial logs found (`serial-*.log`) and prints two lines per
log (CAN idle / active): box, id, version, log duration and min / mean / max of the `Core0DebugCount` rate.

[... read more ...](docs/analyze_core0_load.md)

### `mongo_signals`

Retrieves box signal data (`etruck_data.<box>_data`) from MongoDB as CSV, filtered by signal
name regex and time range. Uses the MongoDB connection saved in VS Code (`estino4`) by default.

[... read more ...](docs/mongo_signals.md)

### `blf_timing`

Measures the timestamp accuracy of a box BLF on a parallel test bus: spread of the channel
timestamps per frame, interval error of back-to-back frames against the calculated frame length,
lost frames.

[... read more ...](docs/blf_timing.md)

### `ts_timing`

Timing of the box time series (MongoDB): the record time `Tm` against the receive time of the
same frame in the BLF and its PC transmit time, latency and jitter per channel and channel group.

[... read more ...](docs/ts_timing.md)

### `can_frame_time`

Prints the duration of a CAN / CAN FD frame on the bus for a nominal and a data bit rate, for one
DLC or all DLC values.

[... read more ...](docs/can_frame_time.md)

### `run_perf_test`

Runs one test session: serial log of the box in the background, TRC replay with `can_send_trc`,
then Core0 load (`analyze_core0_load`), the sequence counter signals between send start and stop
(`mongo_signals`), the BLF with `blf_timing`, the time series timing (`ts_timing`) and a test
protocol (`run_perf_test.md`), all in one result folder.

[... read more ...](docs/run_perf_test.md)

### `serial_log_with_ts`

Logs a serial port (box debug output) to a file and to stdout with a PC time stamp on every line.

[... read more ...](docs/serial_log_with_ts.md)

### `boot_programmer`

Loads a firmware image (Intel HEX) into the Gen2 bootloader over the serial port and writes it to
the flash, like the BootImagerGen2. Without `--port` it runs against a simulated target.

[... read more ...](docs/boot_programmer.md)

### `generate_trigger_trc`

Creates a PCAN trace (`.trc`, multi bus) with CAN frames that fire the triggers of a
`TriggerSpecification*.json`; the busses are taken from the system config. With `--negative` it
also writes frames that must not fire a trigger. Writes to stdout by default.

[... read more ...](docs/generate_trigger_trc.md)

### `convert_blf_to_trc`

Converts a Vector BLF log (`.blf`) into a PCAN trace (`.trc`, version 2.1, multi bus) that can be
replayed with `can_send_trc`. Supports classic, remote and CAN FD frames; error frames are skipped.
With `-c` only selected channels are converted.

[... read more ...](docs/convert_blf_to_trc.md)

### `evaluate_signal_results`

Summarizes a signal test result CSV per channel and frequency and over all channels: TXRX and
MATCHING pass rates, min / max / mean / median of `JITTER_jitter_max_abs`, sum of missing matches.

[... read more ...](docs/evaluate_signal_results.md)


### `lin_send_ldf`

Send LIN frames from an LDF file over a PLin-compatible interface.

[... read more ...](docs/lin_send_ldf.md)