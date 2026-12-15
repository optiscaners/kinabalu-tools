# convert_blf_to_trc

Converts a Vector BLF log file (`.blf`, e.g. from CANalyzer / CANoe) into a PEAK TRC trace
(version 2.1, multi bus) that can be replayed with [can_send_trc](can_send_trc.md).

## Usage

```sh
convert_blf_to_trc <in.blf> [-o out.trc] [-c CH ...] [-v]
```

| Option | Meaning |
|---|---|
| `-o`, `--output` | Output file (default: input file name with suffix `.trc`) |
| `-c`, `--channel` | Only convert these BLF channels, 1-based as shown in CANalyzer / CANoe |
| `-v`, `--verbose` | Print every converted frame |
| `-h`, `--help` | Show help |

### Examples

```sh
convert_blf_to_trc logs/drive.blf                    # -> logs/drive.trc
convert_blf_to_trc logs/drive.blf -o drive_can2.trc -c 2
can_send_trc -c examples/cansendtrc_config.json a logs/drive.trc
```

## Conversion

| BLF | TRC |
|---|---|
| Channel `n` (CAN 1, CAN 2, ...) | Bus `n` |
| Time of the first converted frame | `$STARTTIME`, offset 0 |
| Classic data frame | Type `DT` |
| Remote frame | Type `RR` (no data) |
| CAN FD frame | Type `FD`, with bit rate switch `FB`; with error state indicator `BI` / `FE` |
| Rx / Tx direction | `Rx` / `Tx` |
| Error frame | Skipped and counted |

The length column holds the number of data bytes (e.g. `64` for a full CAN FD frame), as
written by [generate_trigger_trc](generate_trigger_trc.md) and as `can_send_trc` needs it on PCAN.

Frames are read and written one by one, so large BLF files do not have to fit into memory.

## Exit code

| Code | Meaning |
|---|---|
| 0 | OK |
| 1 | No frame converted (empty output, e.g. wrong `-c` channel) |
| 2 | Usage error, or the input cannot be read |
