# mongo_signals

Retrieves box signal data from MongoDB and writes it as CSV, one line per sample time.
Used for the timestamp precision test: the test signals (`TS_*_C02` … `TS_*_C20`) of all
channels under test are fetched side by side.

## Data

Database `etruck_data`, collection `<box>_data` (for example `990000002001_data`).
One document per sample time `Tm` (Unix time in seconds, unique index), one field per signal:

```json
{"Tm": 1797245700.02, "TS_T1_Seq_C02": 531.0, "TS_T1_Seq_C03": 533.0, ...}
```

## Usage

```sh
mongo_signals [-s <regex> ...] [--from <time>] [--to <time>] [-n <N>] [-l] [-o <file.csv>] [-d <sep>]
              [--box <serial> | --collection <name>] [--db <name>] [--uri <uri> | -c <name>]
```

| Option | Meaning |
|---|---|
| `-s`, `--signal <regex>` | Signal name regex (Python `re.search`), may be repeated. Default: all signals |
| `--from <time>` | First sample time (inclusive) |
| `--to <time>` | End time (exclusive) |
| `-n`, `--last <N>` | Only the last N documents of the time range that contain a selected signal |
| `-l`, `--list` | List the selected signal names with their sample counts instead of the data |
| `-o`, `--out <file>` | Output CSV file (default: stdout) |
| `-d`, `--sep <sep>` | Column separator (default: `,`) |
| `--box <serial>` | Box serial, collection `<serial>_data` (default: `990000002001`) |
| `--collection <name>` | Collection name, overrides `--box` |
| `--db <name>` | Database (default: `etruck_data`) |
| `--uri <uri>` | MongoDB connection string |
| `-c`, `--connection <name>` | Part of the name of the VS Code MongoDB connection (default: `estino4`) |
| `--timeout <s>` | Server selection timeout (default: 5 s) |

Time formats for `--from` / `--to`: ISO time (`2026-12-14T10:55:00`, UTC if no zone is given),
Unix seconds, or relative to now (`30s`, `10m`, `2h`, `1d`).

Output columns: `time` (ISO UTC, ms), `Tm`, then the selected signals in natural order.
A signal missing in a document gives an empty cell; documents without any selected signal
are skipped. A summary line (rows, signals) goes to stderr.

## Connection

The first one given is used:

1. `--uri mongodb://user:password@host:port/`
2. environment variable `K6U_MONGO_URI`
3. the connection saved in VS Code by the *MongoDB for VS Code* extension whose name contains
   `--connection` (default `estino4`). The password is read from the VS Code secret storage
   (Windows only: DPAPI + AES-GCM, as VS Code / Electron store it). It is not printed or written
   anywhere.

## Examples

```text
> mongo_signals --list -s "^TS_T1"
> mongo_signals -s "^TS_T1_Seq" --from 2026-12-14T10:50 --to 2026-12-14T11:00 -o t1.csv
> mongo_signals -s "TS_T1_Seq_C0[23]" --from 2026-12-14T10:55:00 --to 2026-12-14T10:55:00.3
time,Tm,TS_T1_Seq_C02,TS_T1_Seq_C03
2026-12-14T10:55:00.020Z,1797245700.020,531.0,533.0
2026-12-14T10:55:00.120Z,1797245700.120,540.0,542.0
2026-12-14T10:55:00.220Z,1797245700.220,549.0,551.0
> mongo_signals -s Latitude -n 10
```
