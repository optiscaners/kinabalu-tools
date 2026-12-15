# analyze_core0_load

Core0 load summary of box serial logs: two lines per log file (CAN idle and CAN active)
with box, id, version, log duration and min / mean / max of the `Core0DebugCount` rate.

The logs are the output of [serial_log_with_ts](serial_log_with_ts.md). Each log is evaluated
with [analyze_serial_log](analyze_serial_log.md), the one of the same kinabalu-tools installation
(`python -m k6u.tools.analyze_serial_log`).

## Usage

```sh
analyze_core0_load [<path> ...] [-d <sep>] [--no-header]
```

| Option | Meaning |
|---|---|
| `<path>` | Log files or directories (default: `.`). Directories are searched recursively for `serial-*.log` and `serial_*.log` |
| `-d`, `--sep <sep>` | Column separator (default: `, `), e.g. `-d ";"` for Excel |
| `--no-header` | Do not print the column header line |
| `-h` | Show help |

## Evaluation

For every log file, one line per state (`idle`, `active`):

| Column | Source |
|---|---|
| `box`, `id`, `version` | First line of the log: `# serial_log_with_ts: box=... version=... id=...` |
| `duration_s` | Time between the first and the last time stamped line of the log, in seconds |
| `state` | `idle` or `active`, see below |
| `core0_min`, `core0_mean`, `core0_max` | `analyze_serial_log` output lines without `#` and class `Core0DebugCount`: first value after the name |
| `file` | Path of the log file |

### State

Every `Core0DebugCount` value is assigned to the state of the last CAN sum line of
`analyze_serial_log` before it (`<ts>, CAN, <nbframes>, <nbmatches>`):

| State | CAN sum line |
|---|---|
| `idle` | `<nbframes>` = 0 (`CAN, 0.0`), or no CAN sum line yet |
| `active` | `<nbframes>` > 0 |

Both lines are always printed; a state without values gets `n/a` as min / mean / max.
`duration_s` is the duration of the whole log in both lines.

## Example

```text
> analyze_core0_load C:\Work\feature\HwGen29a\24-timestamp-prec
box, id, version, duration_s, state, core0_min, core0_mean, core0_max, file
990000002001, Pegasus20TimeStampingGen2, 0.2.0, 20.1, idle, 47.3, 47.8, 48.0, ...\TC1-Leerlauf\serial-990000002001-0.2.0-20261214-070617.log
990000002001, Pegasus20TimeStampingGen2, 0.2.0, 20.1, active, n/a, n/a, n/a, ...\TC1-Leerlauf\serial-990000002001-0.2.0-20261214-070617.log
990000002001, Pegasus20TimeStampingGen2, 0.2.1, 27.1, idle, 48.2, 48.4, 48.6, ...\TC1-Leerlauf\serial-990000002001-0.2.1-20261214-092217.log
990000002001, Pegasus20TimeStampingGen2, 0.2.1, 27.1, active, 38.4, 39.2, 40.2, ...\TC1-Leerlauf\serial-990000002001-0.2.1-20261214-092217.log
```
