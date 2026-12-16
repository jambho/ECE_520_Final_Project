# ECE 520 Final Project: Hardware vs. Software Trading Decision Engine on the Zynq-7000
 Garrett Ponce and Jamal Bhola
 
## Overview

This project builds a small high-frequency-trading (HFT) decision engine on a Digilent
**Zybo Z7-10** (Zynq-7000 `xc7z010clg400-1`). It implements the same strategy twice:

- **PS path:** a C function (`sw_decide()`) running bare-metal on the ARM Cortex-A9.
- **PL path:** a custom Verilog core (`hft_core`) in the FPGA fabric. The ARM drives it
  over AXI4-Lite.

A PC-side exchange simulator streams market quotes to the board over UDP/Ethernet. For
each quote, the board returns a decision: BUY, SELL or NONE, plus price, quantity, any
risk rejects and the running position. The board can make the decision in either the PS
or the PL, chosen per run by a CONFIG packet. The project has two goals:

1. **Correctness.** Both paths must match a Python golden model bit for bit on 12 directed
   and random test streams.
2. **Latency.** Measure and compare how long each path takes, at three levels: the decision
   alone (L1), the whole on-board call (L2) and the PC-to-board round trip (L3).

**Strategy.** The engine uses order-book imbalance. With
`imb = bid_sz − ask_sz` and `tot = bid_sz + ask_sz`, it BUYs at the ask when
`imb·256 > THRESH·tot` and SELLs at the bid when `−imb·256 > THRESH·tot`. It trades only
when the book is valid and the spread is at most `MAX_SPREAD`. Four risk checks can block
an order: **SIZE** (order quantity > `MAX_ORDER_SZ`), **POSITION** (|new position| >
`MAX_POS`), **RATE** (more than `RATE_MAX` orders in a `RATE_WIN_US` window, with 32-bit
timestamp wrap) and **KILL** (`ENABLE = 0`). All arithmetic is integer; there is no
division or floating point.

### Repository layout

| Path | Contents |
|------|----------|
| `hw/src/hft_core.v` | Custom RTL decision core (the same file is packaged in `hw/ip_repo/`) |
| `hw/ip_repo/hft_engine_1_0/` | Custom AXI4-Lite IP `hft_engine` that wraps `hft_core` |
| `hw/sim/` | Self-checking testbench `tb_hft_core.v` and vector files `vectors_s01..s13.txt` |
| `hw/hft_engine/` | Vivado 2023.2 project, block design `system.bd` and exported `system_wrapper.xsa` |
| `sw/hft_app/src/` | Vitis bare-metal app: lwIP UDP server, PS strategy, PL driver, latency and PMU profiling |
| `host/` | Python golden model, stream generator, exchange simulator, analysis scripts |
| `results/` | Per-quote result CSVs, summary tables ([`results/summary.md`](results/summary.md)) and plots |
| `docs/reports/` | Copies of the Vivado reports and RTL simulation log cited below |

---

## Design Summary

### System architecture

![System overview: PC host, Zynq PS (ARM Cortex-A9) and Zynq PL (FPGA)](docs/images/system_overview.png)

**Block design (`system.bd`).** The block design has four IP blocks:
`processing_system7` (DDR, Ethernet GEM0, UART and FCLK_CLK0 = 100 MHz), `axi_interconnect`
(with an automatic `axi_protocol_converter`), `proc_sys_reset` and the custom
`hft_engine` IP at base address `0x43C0_0000`. The whole PL runs on one clock domain,
`clk_fpga_0`.

**Message flow.** The PC first sends a CONFIG packet: mode (0 = PS, 1 = PL), thresholds,
risk limits and a state-reset flag. The board answers with CONFIG_ACK. After that, every
32-byte QUOTE gets a 48-byte DECISION reply. The reply carries the decision, the PL cycle
count and the board-side timestamps (`XTime`, 333.33 MHz global timer) used for latency
analysis.

### Custom RTL: `hft_core` (`hw/src/hft_core.v`)

The core is a five-state FSM: `IDLE → CALC → DECIDE → RISK → COMMIT`. A decision takes
exactly **5 clock cycles (50 ns at 100 MHz)**, whatever the data.

| State | Work done |
|-------|-----------|
| `IDLE` | On `start`, latch the quote (ts, bid/ask price, 16-bit bid/ask size), set `busy` |
| `CALC` | `lhs = imb·256` (27-bit signed), `rhs = THRESH·tot` (8×17 multiply → **DSP48E1**), spread/validity check, rate-window expiry `(ts − win_start) ≥ RATE_WIN_US` (unsigned, wraps) |
| `DECIDE` | Signed compare for BUY/SELL, select price, compute `new_pos` in **33 bits** so `position ± qty` cannot overflow, update the rate window |
| `RISK` | Build the 4-bit reject vector `{KILL, RATE, POSITION, SIZE}` with `\|new_pos\|` as a 33-bit unsigned magnitude |
| `COMMIT` | If accepted, update `position` and `win_count`; register the outputs, the cycle count and `done` |

**Design decisions:**

- **Exact integer equivalence with the C and Python models.** The threshold test multiplies
  both sides out (`imb·256` vs `THRESH·tot`) instead of dividing, so all three
  implementations produce identical results. Widths were sized for the worst case
  (18-bit `imb`, 17-bit `tot`, 33-bit `new_pos`). The timestamp difference deliberately
  wraps modulo 2³², like `uint32_t` arithmetic in C.
- **Multi-cycle FSM instead of a single-cycle combinational path.** Splitting the work
  into registered stages keeps the longest path (compare → 33-bit add) inside 10 ns with
  1.6 ns to spare. 5 cycles is still well under the cost of one AXI transaction (~200 ns).
- **Synchronous active-low reset and a separate `clear_state`.** `clear_state` zeroes the
  position and rate-window state without touching the configuration, matching the
  `reset_state` field of the CONFIG packet.
- **Fixed latency, measured in hardware.** The core counts its own cycles (`cycles`
  register), so L1 latency comes from the hardware rather than a software timer.

### AXI4-Lite wrapper: `hft_engine` IP

The wrapper is the Vivado "Create and Package IP" AXI4-Lite slave template (32 registers,
7-bit address). Two changes were made to it:

- A write to `CTRL` (offset `0x00`) with bit 0 set produces a one-cycle **start** pulse.
  Bit 1 produces **clear_state**. Bit 2 is a persistent **ENABLE** (kill switch).
- The read mux returns live core outputs in place of the template registers.

| Offset | Name | Dir | Contents |
|-------:|------|-----|----------|
| 0x00 | CTRL | W | b0 start (pulse), b1 clear_state (pulse), b2 enable |
| 0x04 | STATUS | R | b0 done, b1 busy |
| 0x08–0x18 | TS, BIDPX, BIDSZ, ASKPX, ASKSZ | W | Quote (sizes use bits [15:0]) |
| 0x1C–0x34 | THRESH, MAXSPR, OQTY, MAXOSZ, MAXPOS, RMAX, RWIN | W | Configuration |
| 0x38 | DACT | R | b[1:0] action, b[11:8] reject |
| 0x3C–0x48 | DPX, DQTY, POS, CYC | R | Price, qty, signed position, cycle count |
| 0x4C | VERSION | R | `0x48465401` ("HFT", v1), checked by `pl_check()` at boot |
| 0x50 | SCRATCH | R/W | Used by the AXI read/write micro-benchmarks |

### Firmware (`sw/hft_app/src/`)

- `net_udp.c`: lwIP raw-API UDP server. It validates CONFIG ranges, sends each quote to the
  PS or PL path and timestamps the call with `XTime_GetTime()`.
- `strategy_sw.c` / `strategy_body.inc`: the PS reference implementation. The same body
  is compiled twice: once plain, and once with PMU cycle stamps for the per-stage profile.
- `pl_driver.c`: `pl_decide()` = write 5 quote registers → write CTRL.start → poll STATUS.done
  (bounded at 100,000 polls, so a hung core cannot hang the board) → read 5 result registers.
- `latency.c`, `profile.c`, `pmu.h`: AXI micro-benchmarks and Cortex-A9 PMU counters
  (cycles, instructions, branch mispredicts, I/D-cache misses).

---

## Verification and Results

Verification has three layers, all checked against one Python golden model
(`host/golden_model.py`):

```
golden_model.py -> gen_streams.py -> host/streams/*.csv -> exchange_sim.py -> board (PS & PL)
                                  ->  hw/sim/vectors_*.txt -> tb_hft_core.v -> hft_core (RTL)
```

### 1. Golden model and test streams

`golden_model.py` is a literal, integer-only implementation of the spec. Running it directly
checks it against hand-computed cases (including the 32-bit timestamp wrap). `gen_streams.py`
then generates 13 deterministic streams from fixed seeds. It also checks that each stream
actually exercises its purpose: for example, s07 must reject every order with SIZE only,
and s11 must have a RATE reject inside a window that spans the wrap. The stream is not
written if a check fails.

| Stream | Quotes | What it exercises |
|--------|-------:|-------------------|
| s01_balanced | 1000 | No trades: \|imbalance\| ≤ threshold |
| s02 / s03 buy / sell signal | 1000 each | Every quote trades; s03 drives the position toward −2³⁰ |
| s04_threshold_edges | 500 | `imb·256 == THRESH·tot` and ±1 on each side |
| s05_wide_spread | 1000 | Spread limit and its boundary |
| s06_invalid_quotes | 600 | Locked, crossed and zero-size books; extreme prices |
| s07–s10 | 500–740 | One risk check each: SIZE, POSITION, RATE, KILL |
| s11_ts_wrap | 600 | Timestamps wrap past 2³² twice; rate windows span the wrap |
| s12_random_fuzz | 10000 | Random sizes, spreads, prices and timestamp jumps with tight limits |
| s13_latency_run | 12000 | Mix of all the above, used for latency runs |

### 2. RTL simulation (Vivado Simulator)

`hw/sim/tb_hft_core.v` is a self-checking, file-driven testbench. It reads a config line
and then one line per quote with the expected outputs. It pulses `start`, waits for
`done` (with a timeout) and compares action, reject, price, qty and signed position on
every quote. It also checks that every decision takes the same number of cycles as the
first one.

**Result: all 13 vector files pass. 30,040 quotes, 0 mismatches, 5 cycles per decision.**
(Log: [`docs/reports/rtl_sim_results.txt`](docs/reports/rtl_sim_results.txt).)

**Waveforms.** The start of the `vectors_s02_buy_signal.txt` run in the Vivado simulator,
grouped by signal type. Only the first view shows the time axis; the others are cropped
from the same run.

*Control and status.* `rstn` is released at about 40 ns, then one `clear_state` pulse
arrives before the first `start`. `busy` rises on the edge that samples `start` and stays
high for four clocks. `done` then rises as `busy` falls and holds until the next `start`.
The testbench issues a new quote every 80 ns.

![Control and status waveforms: clk, rstn, start, clear_state, busy, done](docs/images/wave_control.png)

*Quote inputs.* `ts_us` climbs from 1114 to 1628 µs. The bid is 10000–10004 and the ask
10003–10008, and the bid size is much larger than the ask size on every quote, which drives
the BUY signal.

![Quote input waveforms: ts_us, bid_px, bid_sz, ask_px, ask_sz](docs/images/wave_quote.png)

*Configuration inputs.* The settings are written once and stay constant: `thresh` 77
(≈ 0.30), `max_spread` 5, `order_qty` 10, `enable` 1. The risk limits are generous
(`max_order_sz` 100, `max_pos` 2³⁰, `rate_max` 1,000,000, `rate_win_us` 1000), so no order
is rejected.

![Configuration input waveforms: thresholds, risk limits and enable](docs/images/wave_config.png)

*Decision outputs.* Every decision is an accepted BUY (`action` 1, `reject` 0). `price`
follows `ask_px`, `qty` equals `order_qty`, `position` steps up by 10 per decision, and
`cycles` reads 5 every time. These values match the vector file's expected outputs exactly.

![Decision output waveforms: action, reject, price, qty, position, cycles](docs/images/wave_outputs.png)

### 3. On-board hardware test

`run_verify.ps1` runs each of s01–s12 through `exchange_sim.py` in both modes on the real
board. Each run compares every decision with the golden model and fails on any mismatch,
timeout, malformed reply or wrong mode.

**Result: 0 mismatches on all 24 runs** (12 streams × PS/PL, 18,040 quotes per mode). The PL
reported `pl_cycles = 5` on every quote. The reject counts also match the intent of each
stream: for example, 375 SIZE rejects in s07, 177 POSITION in s08, 282 RATE in s09 and
375 KILL in s10. (Full table: [`results/correctness_summary.csv`](results/correctness_summary.csv).)

### Latency results

Three runs of the 12,000-quote s13 stream per mode, each run preceded by a warm-up
(`run_latency.ps1`), giving 36,000 samples per mode.

| Metric | PS (ARM, C) median | PL (FPGA) median | Notes |
|--------|------------------:|-----------------:|-------|
| **L1: decision only** | 135 ns (p99 216, σ 36) | **50 ns (p99 50, σ 0)** | PL is **2.7× faster** and fully deterministic |
| PL data transfer over AXI | — | 2,056 ns | 6 AXI writes + ~7 AXI reads at ~200 ns each |
| **L2: whole on-board call** | **177 ns** | 2,148 ns | PS is ~12× faster end to end on the board |
| L3: PC round trip | 1,447 µs | 1,445 µs | Dominated by the PC network stack; no measurable difference |

The PS figure is an `XTime` timer around `sw_decide()`, minus the 42 ns timer overhead. The
PL figure is the core's own cycle counter × 10 ns. The medians of the three runs were
identical in both modes, so there was no drift between runs.

**Where the PL call's time goes (median):** write quote 953 ns → start + poll 296 ns →
**PL decides 50 ns** → read result 807 ns. AXI micro-benchmarks
([`results/microbench.txt`](results/microbench.txt)): one AXI read ≈ 196 ns, one AXI write
≈ 232 ns (258 ns with a DSB barrier).

**Where the C function's time goes:** PMU counters over the latency stream give
~80 CPU cycles and ~69 instructions per decision, with 2.5 branch mispredictions. When the
same quotes are sorted by action (easy to predict), mispredictions drop to 0.2 and the cost
drops to ~60 cycles, so mispredictions cost about 30 ns. With caches flushed, one decision
costs ~563 cycles, which explains the long tail of the PS distribution.

Plots in `results/`:

| | |
|---|---|
| ![Processing time](results/processing_time.png) | ![Latency breakdown](results/breakdown.png) |
| ![L2 CDF](results/l2_cdf.png) | ![L3 CDF](results/l3_cdf.png) |
| ![L2 histogram](results/l2_histogram.png) | ![C function profile](results/c_function_profile.png) |

### Resource utilization

Post-placement, whole design (`system_wrapper`, xc7z010clg400-1). Full report:
[`docs/reports/system_wrapper_utilization_placed.rpt`](docs/reports/system_wrapper_utilization_placed.rpt).

| Resource | Used | Available | Util % |
|----------|-----:|----------:|-------:|
| Slice LUTs | 1,337 | 17,600 | 7.60 |
| ↳ LUT as logic | 1,277 | 17,600 | 7.26 |
| ↳ LUT as shift register | 60 | 6,000 | 1.00 |
| Slice registers (FF) | 1,794 | 35,200 | 5.10 |
| F7 muxes | 128 | 8,800 | 1.45 |
| Occupied slices | 651 | 4,400 | 14.80 |
| DSP48E1 | 1 | 80 | 1.25 |
| Block RAM | 0 | 60 | 0.00 |
| BUFG | 1 | 32 | 3.13 |
| Bonded IOPADs (PS MIO/DDR) | 130 | 130 | 100.00 (fixed PS pins) |

The `hft_engine` IP alone (out-of-context synthesis) uses **983 LUTs, 1,335 FFs and 1 DSP**.
Most of this is the 32 × 32-bit AXI register file and its read mux; the decision core
itself is a small part of it. The rest of the design is the interconnect, protocol
converter and reset block.

**Power** (post-route, vectorless): 1.531 W total. The PS7 accounts for 1.401 W of that and
the `hft_engine` IP for 0.009 W.

### Timing summary

Post-route, Vivado 2023.2. Full report:
[`docs/reports/system_wrapper_timing_summary_routed.rpt`](docs/reports/system_wrapper_timing_summary_routed.rpt).

| Clock | Period | WNS (setup) | TNS | WHS (hold) | THS | WPWS | Failing endpoints |
|-------|-------:|------------:|----:|-----------:|----:|-----:|------------------:|
| `clk_fpga_0` | 10.000 ns (100 MHz) | **+1.593 ns** | 0.000 | +0.029 ns | 0.000 | +4.020 ns | 0 / 5,065 |

**All user-specified timing constraints are met.** `check_timing` reports no unclocked
registers, no unconstrained endpoints and no loops. The routing report shows 0 nets with
routing errors. The methodology DRC has 0 violations.

The **critical path** runs from `u_core/lhs_reg[9]` to `u_core/new_pos_reg[31]`. It is the
`DECIDE` state's 27-bit signed BUY/SELL compare feeding the 33-bit `position ± qty` add:
18 logic levels (14 CARRY4), 8.14 ns data path (59% logic, 41% routing). From the slack,
the core could run at roughly 115–119 MHz without changes.

---

## Known Issues and Limitations

- **The PL is faster at deciding but slower end to end.** The core decides in 50 ns vs.
  135 ns, but moving one quote in and one result out over memory-mapped AXI4-Lite takes
  ~2.06 µs, about 40× the compute time. As a result, the PS path is ~12× faster for a full
  on-board call (177 ns vs. 2,148 ns). A real speedup needs a different interface: AXI4-Stream
  with DMA, a wider burst interface, or (as in production HFT) parsing packets directly in
  the PL so that the CPU and AXI-GP port are out of the data path.

---

## References

**AMD/Xilinx documentation**

- *Zynq-7000 SoC Technical Reference Manual*, UG585: PS architecture, M_AXI_GP ports, global timer.
- *Vivado Design Suite: AXI Reference Guide*, UG1037: AXI4-Lite handshake used by the IP wrapper.
- *Vivado Design Suite User Guide: Creating and Packaging Custom IP*, UG1118: the AXI4-Lite slave template behind `hft_engine`.
- *Vivado Design Suite User Guide: Designing IP Subsystems Using IP Integrator*, UG994: block design.
- *Processing System 7 v5.5 Product Guide*, PG082; *AXI Interconnect v2.1 Product Guide*, PG059; *Processor System Reset Module*, PG164.
- *7 Series DSP48E1 Slice User Guide*, UG479: DSP inference and the MREG/PREG warning.
- *Vivado Design Suite User Guide: Logic Simulation*, UG900 (xsim); *Design Analysis and Closure Techniques*, UG906 (timing reports).
- *Vitis Unified Software Platform Documentation: Embedded Software Development*, UG1400: standalone BSP, `xil_io`, `xtime_l`.
- [Xilinx/embeddedsw `lwip_echo_server`](https://github.com/Xilinx/embeddedsw): template for the firmware's lwIP setup; [AMD/Xilinx wiki: Standalone lwIP library](https://xilinx-wiki.atlassian.net/wiki/spaces/A/pages/18842366/Standalone+LWIP+library).

**Arm and board documentation**

- Arm, *Cortex-A9 Technical Reference Manual* (DDI 0388): Performance Monitor Unit events used in `pmu.h`.
- Digilent, [*Zybo Z7 Reference Manual*](https://digilent.com/reference/programmable-logic/zybo-z7/reference-manual) and board files (`digilentinc.com:zybo-z7-10:part0:1.1`).

**Networking and host software**

- [lwIP 2.1.x UDP raw API](https://www.nongnu.org/lwip/2_1_x/group__udp__raw.html).
- Python standard library: [`socket`](https://docs.python.org/3/library/socket.html), [`struct`](https://docs.python.org/3/library/struct.html), [`time.perf_counter_ns`](https://docs.python.org/3/library/time.html#time.perf_counter_ns); NumPy and Matplotlib for `analyze.py`.

**Strategy background**

- M. D. Gould and J. Bonart, "Queue Imbalance as a One-Tick-Ahead Price Predictor in a
  Limit Order Book," [arXiv:1512.03492](https://arxiv.org/abs/1512.03492), 2015: the
  imbalance signal used by the strategy.
- [hftbacktest: Market Making with Alpha, Order Book Imbalance](https://hftbacktest.readthedocs.io/en/latest/tutorials/Market%20Making%20with%20Alpha%20-%20Order%20Book%20Imbalance.html).

**Project documents**

- `ECE_520_Final_Project_Proposal.pdf`: original proposal and behavioural spec.
