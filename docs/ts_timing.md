# ts_timing

Measures the timing of the box time series (interval data in MongoDB) on the parallel test bus.
`run_perf_test` calls it after the MongoDB export and the BLF download.

## Idea

The box writes a time series record about every 100 ms. Each record has the record time `Tm`
(box clock, UTC, 10 ms resolution) and, per channel, the newest value of the signal. The test
frames carry a 32-bit sequence counter, so the counter value in a record tells exactly which
frame the value comes from. For this frame two other times are known:

- its **receive time** on the same channel in the BLF (box clock, about 0.5 ms accuracy, see
  [blf_timing](blf_timing.md));
- its **transmit time** on the PC ([can_send_trc](can_send_trc.md) `--tx-log`).

Per record and channel:

| Value | Definition | Shows |
|---|---|---|
| L_rx | `Tm` − BLF receive time of the frame | Delay of the time series path in the box. Same clock, no offset. |
| L_tx | `Tm` − (PC transmit time + offset) | End-to-end delay from the sender. Contains the sender jitter. |
| Jitter | L − median(L) per channel | Variation of the delay |

The offset is the box − PC clock offset. It is measured at the trigger frame (BLF receive time −
PC transmit time). Without a trigger frame it is the median of (receive − transmit) over the
counter frames; without both, `--offset` is used. The absolute delay between PC and bus cannot be
separated from the clock offset, so the mean of L_tx is only as good as this offset.

## Usage

```sh
ts_timing <signals.csv> [--tx <can_send_trc_tx.csv>] [--blf <file.blf> ...] [--id <id>]
          [--trigger-id <id>] [--offset <s>] [-g NAME=FIRST-LAST ...] [-o <metrics.json>]
          [--plot <drawing.svg>]
```

| Option | Meaning |
|---|---|
| `<signals.csv>` | [mongo_signals](mongo_signals.md) export of the counter signals: column `Tm` and one column `<name>_C<channel>` per channel (`TS_T2_Seq_C02` → Can2) |
| `--tx <file.csv>` | Transmit time log of can_send_trc (`--tx-log`). Needed for L_tx |
| `--blf <file.blf>` | BLF file(s) of the box. Needed for L_rx and the measured offset |
| `--id <id>` | ID of the counter frame, counter in bytes 0–3 little endian, default `0x102` |
| `--trigger-id <id>` | ID of the trigger frame, for the offset |
| `--offset <s>` | Box − PC offset if it cannot be measured |
| `-g NAME=FIRST-LAST` | Channel group, repeatable, default `MCMCAN=2-12 SPI=13-20` |
| `-o <file.json>` | Write all results as JSON |
| `--plot <file.svg>` | Write a drawing of the TX / RX time differences (see below) |

## Output

The report has these parts:

1. Records, channels, time range and the box − PC offset with its source.
2. L_rx and L_tx: latency and jitter (n, mean, sd, p1, p50, p99, max in ms) over all channels and
   per channel group, then the latency per channel. Counter values without a frame in the BLF or the
   transmit log are counted (`values without frame`).
3. Sender: BLF receive time − PC transmit time − offset per counter frame. Shows how good the PC
   transmit times are.
4. Record interval `Tm(r) − Tm(r−1)`.
5. Stale values: records where a channel has the same counter as in the record before.
6. Headline:
   `L_rx p50/p99/max … ms jitter sd/p99|j| … ms | L_tx … | record interval p50/sd … ms`.

## Drawing

`--plot` writes an SVG (no plot library needed) with three panels over the test time:

1. **TX → RX per frame:** BLF receive time (median over the channels) − PC transmit time − offset.
   Shows how far the PC transmit times scatter around the bus times.
2. **L_rx per record and channel:** `Tm` − BLF receive time.
3. **L_tx per record and channel:** `Tm` − PC transmit time − offset, on the same scale as 2.

Each panel has dashed lines for p50 and p99 with their values. A panel without data (no BLF or no
transmit log) is left out. `run_perf_test` shows the drawing in its protocol.

## Notes

- `Tm` is truncated to 10 ms, so L can be up to 10 ms too small and slightly negative.
- With the current firmware `Tm` is the time Core0 writes the record, and the value is the newest
  one when the CAN core copied its data (every half interval period). L therefore spreads from
  about 0 to 50+ ms. This is the baseline for using the capture time in the time series.

## Example

```text
> ts_timing TS_T2_Seq.csv --tx can_send_trc_tx.csv --blf 990000002001--2026_12_18--10_24_46--standardcantrace.blf --trigger-id 0x10FECA00
...
=> L_rx p50/p99/max 21.7/50.2/54.3 ms jitter sd/p99|j| 15.3/29.6 ms | L_tx ... | record interval p50/sd 100.0/15.0 ms
```
