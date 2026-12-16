# Results summary

Made by `host/analyze.py`.

## Correctness

All checks passed.

| stream | mode | quotes | orders | size | position | rate | kill | mismatches | pl_cycles |
|---|---|---|---|---|---|---|---|---|---|
| s01_balanced | PS | 1000 | 0 | 0 | 0 | 0 | 0 | 0 |  |
| s01_balanced | PL | 1000 | 0 | 0 | 0 | 0 | 0 | 0 | 5 |
| s02_buy_signal | PS | 1000 | 1000 | 0 | 0 | 0 | 0 | 0 |  |
| s02_buy_signal | PL | 1000 | 1000 | 0 | 0 | 0 | 0 | 0 | 5 |
| s03_sell_signal | PS | 1000 | 1000 | 0 | 0 | 0 | 0 | 0 |  |
| s03_sell_signal | PL | 1000 | 1000 | 0 | 0 | 0 | 0 | 0 | 5 |
| s04_threshold_edges | PS | 500 | 200 | 0 | 0 | 0 | 0 | 0 |  |
| s04_threshold_edges | PL | 500 | 200 | 0 | 0 | 0 | 0 | 0 | 5 |
| s05_wide_spread | PS | 1000 | 100 | 0 | 0 | 0 | 0 | 0 |  |
| s05_wide_spread | PL | 1000 | 100 | 0 | 0 | 0 | 0 | 0 | 5 |
| s06_invalid_quotes | PS | 600 | 0 | 0 | 0 | 0 | 0 | 0 |  |
| s06_invalid_quotes | PL | 600 | 0 | 0 | 0 | 0 | 0 | 0 | 5 |
| s07_risk_size | PS | 500 | 375 | 375 | 0 | 0 | 0 | 0 |  |
| s07_risk_size | PL | 500 | 375 | 375 | 0 | 0 | 0 | 0 | 5 |
| s08_risk_position | PS | 600 | 499 | 0 | 177 | 0 | 0 | 0 |  |
| s08_risk_position | PL | 600 | 499 | 0 | 177 | 0 | 0 | 0 | 5 |
| s09_risk_rate | PS | 740 | 560 | 0 | 0 | 282 | 0 | 0 |  |
| s09_risk_rate | PL | 740 | 560 | 0 | 0 | 282 | 0 | 0 | 5 |
| s10_kill_switch | PS | 500 | 375 | 0 | 0 | 0 | 375 | 0 |  |
| s10_kill_switch | PL | 500 | 375 | 0 | 0 | 0 | 375 | 0 | 5 |
| s11_ts_wrap | PS | 600 | 478 | 0 | 0 | 283 | 0 | 0 |  |
| s11_ts_wrap | PL | 600 | 478 | 0 | 0 | 283 | 0 | 0 | 5 |
| s12_random_fuzz | PS | 10000 | 4009 | 0 | 200 | 465 | 0 | 0 |  |
| s12_random_fuzz | PL | 10000 | 4009 | 0 | 200 | 465 | 0 | 0 | 5 |

## Latency

At least 3 runs of 10,000 quotes in each mode.

### Main result: processing time

How long the chip takes to decide once it has the data.

| mode | metric | n | min | median | mean | p99 | max | std |
|---|---|---|---|---|---|---|---|---|
| PS | Processing (ns) | 36,000 | 69.0 | 135.0 | 140.6 | 216.0 | 258.0 | 36.4 |
| PL | Processing (ns) | 36,000 | 50.0 | 50.0 | 50.0 | 50.0 | 50.0 | 0.0 |

The PL is 2.7 times as fast as the PS (median 50 ns vs 135 ns).

- **PS:** timer around `sw_decide()`, minus 42 ns for reading the timer.
- **PL:** the core's own cycle counter x 10 ns.

Median for each run (checks for drift):

| mode | run | median (ns) | p99 (ns) | std (ns) |
|---|---|---|---|---|
| PS | 1 | 135.0 | 216.0 | 36.5 |
| PS | 2 | 135.0 | 213.0 | 36.2 |
| PS | 3 | 135.0 | 219.0 | 36.4 |
| PL | 1 | 50.0 | 50.0 | 0.0 |
| PL | 2 | 50.0 | 50.0 | 0.0 |
| PL | 3 | 50.0 | 50.0 | 0.0 |

### Also noted: data transfer and total time

Data transfer is the time the processor spends sending the quote to the PL, waiting, and reading the result back. The PS has none: its data is already in its memory. L2 is the whole call, including transfer and the timer cost.

| mode | metric | n | min | median | mean | p99 | max | std |
|---|---|---|---|---|---|---|---|---|
| PL | Data transfer (ns) | 36,000 | 2,023.0 | 2,056.0 | 2,056.6 | 2,071.0 | 2,368.0 | 8.9 |
| PS | L2 whole call (ns) | 36,000 | 111.0 | 177.0 | 182.6 | 258.0 | 300.0 | 36.4 |
| PL | L2 whole call (ns) | 36,000 | 2,115.0 | 2,148.0 | 2,148.6 | 2,163.0 | 2,460.0 | 8.9 |
| PS | L3 round trip (µs) | 36,000 | 1,170.8 | 1,447.0 | 2,440.0 | 13,493.9 | 2,205,701.1 | 15,492.5 |
| PL | L3 round trip (µs) | 36,000 | 1,144.8 | 1,444.6 | 2,174.1 | 11,360.4 | 28,166.2 | 1,929.9 |

## Micro-benchmarks (ns)

Times include the timer cost shown in the first row.

| benchmark | min | mean | max |
|---|---|---|---|
| timer_overhead | 42.0 | 42.0 | 60.0 |
| axi_read | 195.0 | 196.5 | 417.0 |
| axi_write | 228.0 | 232.1 | 243.0 |
| axi_write_dsb | 249.0 | 258.0 | 273.0 |
| pl_quote_writes | 984.0 | 991.5 | 1038.0 |
| pl_start_poll | 381.0 | 387.0 | 420.0 |
| pl_result_reads | 837.0 | 846.0 | 861.0 |
| pl_decide | 2115.0 | 2124.0 | 2181.0 |
| sw_decide | 90.0 | 120.0 | 603.0 |

## Where the time goes (median ns)

The PL transfer is split using the micro-benchmarks, scaled to its measured median.

| mode | part | ns |
|---|---|---|
| PS | PC + wire | 1,446,304 |
| PS | Receive, send, timer | 573 |
| PS | PS decides | 135 |
| PL | PC + wire | 1,441,936 |
| PL | Receive, send, timer | 582 |
| PL | Write quote | 953 |
| PL | Start + wait | 296 |
| PL | PL decides | 50 |
| PL | Read result | 807 |

## Where the C function's time goes

From the CPU's own counters (average per decision, measuring cost removed). This method gives 120 ns; the timer gives 141 ns on average, so treat the split as approximate.

| cause | ns |
|---|---|
| Running instructions | 90 |
| Wrong branch guesses | 30 |

| step | ns |
|---|---|
| Strategy | 46 |
| Rate window | 9 |
| Risk checks | 27 |
| Save result | 4 |
| Call, return, other | 33 |

| per decision | during trading | easy-to-guess order | caches emptied (counter check) |
|---|---|---|---|
| CPU cycles | 79.83 | 60.12 | 562.84 |
| Instructions | 68.78 | 58.91 | 84.31 |
| Wrong branch guesses | 2.53 | 0.22 | 5.45 |
| Instruction cache misses | 0.00 | 0.00 | 15.31 |
| Data cache misses | 0.00 | 0.01 | 5.00 |

- Wrong branch guesses: time during trading minus the same quotes sorted by action. An estimate, since sorting also changes some risk results.
- Steps: measured by a copy of the function with time stamps. "Call, return, other" is what is left over.
