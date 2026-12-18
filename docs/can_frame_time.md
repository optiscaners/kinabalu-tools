# can_frame_time

Prints the duration of a CAN / CAN FD frame on the bus for a nominal and a data bit rate.
Uses the same bit layout as [blf_timing](blf_timing.md).

## Usage

```sh
can_frame_time <bitrate> <data_bitrate> [<dlc>] [--classic] [--no-brs] [--id <id>] [--extended] [--fill <byte>]
```

| Option | Meaning |
|---|---|
| `<bitrate>` | Nominal bit rate in bit/s, suffix `k` / `M` allowed (`500k`) |
| `<data_bitrate>` | Data bit rate in bit/s, used for CAN FD with BRS only (`0` for classic CAN / without BRS) |
| `<dlc>` | DLC, CAN FD 0–15, classic CAN 0–8. Without it one line per DLC is printed |
| `--classic` | Classic CAN frame instead of CAN FD |
| `--no-brs` | CAN FD without bit rate switch |
| `--id <id>` | Frame id, for the stuff bits, default `0x102` |
| `--extended` | 29-bit id |
| `--fill <byte>` | Value of every payload byte, for the stuff bits, default `0x00` |

## Output

| Column | Meaning |
|---|---|
| `bits nom`, `bits data` | Bits at the nominal and at the data bit rate |
| `duration us` | Frame duration with the dynamic stuff bits of the given id and payload |
| `no stuff us` | Frame duration without dynamic stuff bits (shortest frame of this layout) |

The duration includes the 3-bit intermission: it is the time from the start of one frame to the
start of a frame sent back-to-back. CAN FD frames include the fixed stuff bits of the CRC field.
The node is error-active (ESI = 0).

## Example

```text
> can_frame_time 500k 5M 8
CAN FD with BRS, 500000 bit/s / 5000000 bit/s, id 0x102, payload 0x00
DLC bytes bits nom bits data duration us no stuff us
  8     8       29       111       80.20       77.40
```
