# evaluate_signal_results

Summarizes a signal test result file (CSV, one row per signal, e.g.
[examples/Pegasus20_Test_Results.csv](../examples/Pegasus20_Test_Results.csv)) per channel and
frequency, and over all channels.

## Usage

```sh
evaluate_signal_results [-o <summary.csv>] [-d <delimiter>] <results.csv>
```

| Option | Meaning |
|---|---|
| `<results.csv>` | Test result file |
| `-o`, `--output` | Also write the summary as CSV file (same delimiter as the input, default `;`) |
| `-d`, `--delimiter` | Delimiter of the input file (default: auto detect `;`, `,` or tab) |
| `-h` | Show help |

Exit code: `0` = ok, `2` = usage or parse error (e.g. missing column, invalid value).

## Evaluated values

The rows are grouped by `channel` and `frequency Hz`. For every group:

| Output column | Calculation |
|---|---|
| `signals` | Number of rows |
| `TXRX %` | `count(TXRX_pass == True) / count(TXRX_pass)` in % |
| `jit min`, `jit max`, `jit mean`, `jit median` | Min / max / mean / median of `JITTER_jitter_max_abs` |
| `MATCH %` | `count(MATCHING_pass == True) / count(MATCHING_pass)` in % |
| `missing` | `sum(MATCHING_missing_matches)` |

The global result calculates the same values over all channels: one row per frequency
(`all` / `1`, `all` / `10`, ...) and one row over all rows (`all` / `all`).

Empty cells are ignored, so they are not counted in a rate. A group without values shows `-`.

## Example

```sh
evaluate_signal_results examples\Pegasus20_Test_Results.csv -o summary.csv
```

Output (shortened):

```text
examples\Pegasus20_Test_Results.csv: 5054 signals

== per channel and frequency ==
channel  freq Hz  signals  TXRX %  jit min  jit max  jit mean  jit median  MATCH %  missing
-------  -------  -------  ------  -------  -------  --------  ----------  -------  -------
      2       10      544   100.0   0.1100   0.1200    0.1184      0.1200    100.0        0
...
     13        1     1050   100.0   0.0300   1.0100    0.6681      0.9900     99.6      263
...

== global (all channels) ==
channel  freq Hz  signals  TXRX %  jit min  jit max  jit mean  jit median  MATCH %  missing
-------  -------  -------  ------  -------  -------  --------  ----------  -------  -------
    all        1     2286   100.0   0.0300   1.0100    0.6373      0.9900     99.8      263
    all       10     2768   100.0   0.0900   0.1200    0.1180      0.1200    100.0        0
    all      all     5054   100.0   0.0300   1.0100    0.3529      0.1200     99.9      263
```

The CSV file (`-o`) has the per channel rows followed by the global rows, with full precision.
