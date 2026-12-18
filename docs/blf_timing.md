# blf_timing

Measures the timestamp accuracy of a box trace (BLF) on a parallel test bus.
`run_perf_test` calls it on the downloaded BLF file.

## Idea

All channels of the box under test are wired to the same bus. Every channel therefore
receives a frame at the same moment (within less than 1 µs). The test frames carry a 32-bit sequence
counter (default: ID `0x102`, bytes 0–3 little endian, as `TS_T2_FD64` from `tstrc.py`). Frames
with the same counter on different channels are the same bus frame. This needs no reference
clock and no PC timing.

## Usage

```sh
blf_timing <file.blf> [<file.blf> ...] [--trc <file.trc> | --burst <n>] [-o <metrics.json>]
           [--frames-csv <frames.csv>] [--id <id>] [--seq-bytes <start:len>]
           [--bitrate <bit/s>] [--data-bitrate <bit/s>] [--ts-point eof|sof] [-g NAME=FIRST-LAST ...]
```

| Option | Meaning |
|---|---|
| `<file.blf>` | BLF file(s) of the box, read in this order |
| `--trc <file.trc>` | The TRC that was sent. Frames with the same TRC time are sent back-to-back (for the interval measure) |
| `--burst <n>` | Without `--trc`: frames are sent in bursts of n back-to-back frames, the first with counter % n = 0 |
| `--id <id>` | ID of the counter frame, default `0x102` |
| `--seq-bytes <start:len>` | Position of the counter in the payload, little endian, default `0:4` |
| `--bitrate`, `--data-bitrate` | Bit rates for the frame length, default 500000 / 5000000 (data rate only used with BRS) |
| `--ts-point eof\|sof` | Where the box takes the timestamp in the frame, default `eof` |
| `-g`, `--group NAME=FIRST-LAST` | Channel group, repeatable. Default `MCMCAN=2-12`, `SPI=13-20` (Pegasus20) |
| `-o <file.json>` | Write all results as JSON |
| `--frames-csv <file.csv>` | Write one line per frame: counter, median time, spread, deviation per channel |

## Measures

1. **Spread S<sub>k</sub>** = max − min of the channel timestamps of frame k, over the frames seen on
   all channels. **Deviation** d<sub>i,k</sub> = t<sub>i,k</sub> − median<sub>i</sub>(t<sub>i,k</sub>),
   per channel and per group (p99 of |d|). This is the relative error between channels.
2. **Interval error** per channel: for two frames sent back-to-back, the gap between their timestamps
   on one channel must equal the length of the second frame on the bus. The length is calculated from
   the bit layout, including dynamic stuff bits, the fixed stuff bits of the CAN FD CRC field and the
   3-bit intermission. e = measured gap − calculated length. This also shows errors that are the same
   on every channel, which the spread can't see.
3. **Lost frames**: counter values missing on a channel between its first and last frame. Frames
   missing only at the start or end of the file are listed separately (`not_in_file`).
4. **Order**: steps between consecutive channel timestamps within one frame, and which channel comes
   first. Fixed steps and groups point to software timestamps taken in a read loop.

The last line is a headline for the result report:

```text
=> S p50/p99/max 555/598/819 us | |d| p99 MCMCAN 369 SPI 468 us | interval sd/p99|e| 190/529 us | lost 0
```

## Example

```text
> blf_timing MyResult_T8a_with_blf\990000002001--2026_12_15--14_20_06--standardcantrace.blf --trc timestamping-v01\trc\TsTest_T8a.trc -o blf_timing.json
frames 5849 (counter 0..5848), complete on all 19 channels: 5847, 2026-12-15T14:19:55.238+00:00 .. 2026-12-15T14:20:07.594+00:00
lost frames: none; not in the file (start/end): {'Can2': 1, ...}
1. spread S_k (max - min over all channels):
  all            mean    542.7 sd    49.8 p1    429.9 p50    555.0 p99    597.5 max    819.0 us
  ...
2. interval error of back-to-back frames (4679 pairs, frame length 1351.2 us calculated, timestamp at EOF):
  gap            mean   1351.9 sd   189.7 p1    870.0 p50   1350.9 p99   1853.0 max   2090.9 us
  error all      mean      0.6 sd   189.7 p1   -480.1 p50      0.0 p99    500.9 max    734.9 us
  ...
```

## Notes

- Absolute (UTC) accuracy is not measured. It needs an external reference, for example a CAN
  interface with hardware timestamps synchronized by NTP/PTP, or GPS PPS.
- The calculated frame length assumes an error-active node (ESI = 0) and no error frames.
- One BLF file covers only part of a long run. Pass several files to cover the whole run.
