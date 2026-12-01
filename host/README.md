# host/: PC-side scripts
## Network setup

- PC Ethernet adapter: static `192.168.1.100/24`, no gateway. The board is `192.168.1.10`.
- Windows firewall: allow **inbound UDP 6001** (or `python.exe`). Every script binds to `192.168.1.100:6001`, so replies are dropped without this rule.
- Board listens on UDP **5001**.

## Typical flow

```powershell
# Self-test: should print PASS
python golden_model.py
# Regenerate streams + vectors (deterministic)
python gen_streams.py

# Goal 1: board running the echo base firmware
python udp_echo_test.py

# One stream (Goal 3: --mode ps must give 0 mismatches on s01-s12)
python exchange_sim.py --stream s08_risk_position --mode ps
python exchange_sim.py --stream s08_risk_position --mode pl

#Verification steps
powershell -ExecutionPolicy Bypass -File run_verify.ps1
powershell -ExecutionPolicy Bypass -File run_latency.ps1
```

`exchange_sim.py` exits with 0 only if the config was ACKed, every quote got a valid
decision in the requested mode, and there were 0 mismatches. It never crashes on bad
replies: timeouts, wrong lengths or types, stale seqs and ICMP errors are counted and the
first 10 are printed. Useful options: `--warmup N`, `--run K`, `--limit N`,
`--timeout-ms`, `--board-ip`, `--host-ip`, `--results-dir`.

**Mode mismatches:** if you ask for `--mode pl` and the board answers with `mode = 0`
(for example, the firmware forced PS because the PL driver is still a stub), every row
counts as a mode mismatch and the run fails, even though the decisions match.

## Testing without the board

```powershell
# Terminal 1. Optional faults: --echo, --drop 0.01, --corrupt 0.01, --no-pl
python fake_board.py
# Terminal 2
python exchange_sim.py --stream s01_balanced --mode ps --board-ip 127.0.0.1 --host-ip 127.0.0.1 --results-dir $env:TEMP\hft
powershell -ExecutionPolicy Bypass -File run_verify.ps1 -BoardIp 127.0.0.1 -HostIp 127.0.0.1 -ResultsDir $env:TEMP\hft
```

## Streams

| Stream | Quotes | What it exercises |
|--------|-------:|-------------------|
| s01_balanced | 1000 | No trades: \|imbalance\| ≤ 0.25 |
| s02_buy_signal | 1000 | Every quote is a BUY at the ask, all accepted |
| s03_sell_signal | 1000 | Every quote is a SELL at the bid; ORDER_QTY = 2^20 drives the position near −2^30 |
| s04_threshold_edges | 500 | `imb·256 == THRESH·tot` (no trade) and ±1 on each side, BUY and SELL |
| s05_wide_spread | 1000 | Spread > MAX_SPREAD blocks trades; boundary at MAX_SPREAD and MAX_SPREAD+1 |
| s06_invalid_quotes | 600 | Locked, crossed and zero-size books, extreme prices: no trades |
| s07_risk_size | 500 | ORDER_QTY 101 > MAX_ORDER_SZ 100: every order rejected with SIZE only |
| s08_risk_position | 600 | MAX_POS 50: hits +50 and −50, then POSITION rejects |
| s09_risk_rate | 740 | 3 orders per 1000 µs: RATE rejects in a burst, accepted again in the next window |
| s10_kill_switch | 500 | ENABLE = 0: every order rejected with KILL only |
| s11_ts_wrap | 600 | ts_us starts at 0xFFFFFF00 and wraps twice; rate windows span the wrap |
| s12_random_fuzz | 10000 | Random sizes, spreads, prices and timestamp jumps with tight limits |
| s13_latency_run | 12000 | Mix of all the above, for the latency runs |

`gen_streams.py` checks each stream's golden outputs against its purpose: for example,
s07 must reject every order with SIZE only, and s11 must have a RATE reject inside a
window that spans the wrap. If a check fails, it prints `FAIL` and exits with 1.
The seeds are fixed, so rerunning it gives byte-identical files.

### Notes for the testbench (Garrett)

- Vector files contain u32 values up to 4294967295 (s06, s11, s12: `ts_us` near the
  wrap and extreme prices), and `exp_position` can be negative. Read the u32 fields into
  32-bit `reg [31:0]` variables and `exp_position` into a signed integer. Don't read
  the u32 fields into `integer`.
- Replay a PS/PL disagreement at seq N (Joint Step C):
  `python gen_streams.py --replay s12_random_fuzz --upto N` writes
  `../hw/sim/vectors_s12_random_fuzz_uptoN.txt` (quotes 0..N, so the state matches).

## Results CSV (spec §2.7)

One row per quote with a header:
`seq, ts_us, bid_px, bid_sz, ask_px, ask_sz, action, reject, price, qty, position,
g_action, g_reject, g_price, g_qty, g_position, match, rtt_ns, t_decision_ticks,
t_board_ticks, pl_cycles, mode`.
If a quote timed out or got a malformed reply, the board fields are empty and `match = 0`.
`rtt_ns` is L3 (`perf_counter_ns`), `t_decision_ticks` is L2 and `pl_cycles` is L1, all
raw values. Convert ticks at `COUNTS_PER_SECOND` (≈ 333.33 MHz) and cycles at 10 ns.

## References

The sources below are useful for understanding, extending or citing them.

### Python standard library (everything the scripts use)

- [`struct`](https://docs.python.org/3/library/struct.html): the `<8I`, `<12I` and
  `<6Ii5I` packet layouts in `protocol.py`. See "Byte Order, Size, and Alignment"
  for why `<` means little-endian with no padding.
- [`socket`](https://docs.python.org/3/library/socket.html): UDP sockets, `bind`,
  `settimeout` and `recvfrom` in `exchange_sim.py`, `udp_echo_test.py` and `fake_board.py`.
- [`time.perf_counter_ns`](https://docs.python.org/3/library/time.html#time.perf_counter_ns):
  the L3 round-trip timer.
- [`csv`](https://docs.python.org/3/library/csv.html),
  [`random`](https://docs.python.org/3/library/random.html) (seeded `random.Random`
  for repeatable streams) and [`argparse`](https://docs.python.org/3/library/argparse.html).
- [Windows Sockets error codes](https://learn.microsoft.com/en-us/windows/win32/winsock/windows-sockets-error-codes-2):
  WSAECONNRESET (10054) is why `exchange_sim.py` catches `ConnectionResetError` on a UDP
  receive after an ICMP port-unreachable.

### Board side and networking

- [lwIP 2.1.x UDP raw API](https://www.nongnu.org/lwip/2_1_x/group__udp__raw.html):
  `udp_new`, `udp_bind`, `udp_recv`, `udp_sendto`, the calls the board side of this
  protocol uses.
- [AMD/Xilinx wiki: Standalone LWIP library](https://xilinx-wiki.atlassian.net/wiki/spaces/A/pages/18842366/Standalone+LWIP+library):
  BSP settings and the list of lwIP example apps.
- [Digilent: Getting Started with Zynq Servers](https://digilent.com/reference/programmable-logic/guides/zynq-servers)
  and the [Zybo Z7 Reference Manual](https://digilent.com/reference/programmable-logic/zybo-z7/reference-manual).
- [Wireshark User's Guide](https://www.wireshark.org/docs/wsug_html_chunked/): capturing
  `udp.port == 5001` and exporting packet timestamps for an L3 check that excludes Python's overhead.

### Strategy and testing background

- M. D. Gould and J. Bonart, "Queue Imbalance as a One-Tick-Ahead Price Predictor in a
  Limit Order Book," [arXiv:1512.03492](https://arxiv.org/abs/1512.03492), 2015. It
  defines the imbalance `(bid_sz − ask_sz)/(bid_sz + ask_sz)`, which the golden model
  compares against `THRESH/256` by cross-multiplying.
- [hftbacktest tutorial: Market Making with Alpha, Order Book Imbalance](https://hftbacktest.readthedocs.io/en/latest/tutorials/Market%20Making%20with%20Alpha%20-%20Order%20Book%20Imbalance.html):
  an imbalance signal used in a full backtest.
- [cocotb documentation](https://docs.cocotb.org/): Python testbenches that call a Python
  reference model, an alternative to the vector-file flow used here.

### Similar GitHub repositories

| Repository | Language | What's similar |
|------------|----------|----------------|
| [Xilinx/embeddedsw](https://github.com/Xilinx/embeddedsw), `lib/sw_apps/lwip_echo_server` and `lib/sw_apps/lwip_udp_perf_client` | C | The lwIP echo template the firmware started from, plus the official UDP example apps. They're the counterpart to `udp_echo_test.py`. |
| [delhatch/Zynq_UDP](https://github.com/delhatch/Zynq_UDP) | C | Zedboard bare-metal project that sends and receives UDP. It's close to the board-side J1.4 step. |
| [cocotb/cocotb](https://github.com/cocotb/cocotb), `examples/adder` | Python | A Verilog design checked against a Python model (`adder_model`), the same golden-model idea as `golden_model.py`. |
| [we-z/Orderbook-HFT](https://github.com/we-z/Orderbook-HFT) | Python | An order-book-imbalance trading strategy in Python. |
| [nkaz001/hftbacktest](https://github.com/nkaz001/hftbacktest) | Rust / Python | HFT backtester that models feed and order latency. Its order-book imbalance example matches this strategy. |
| [Surbeivol/PythonMatchingEngine](https://github.com/Surbeivol/PythonMatchingEngine) | Python | Python matching engine and market simulator that models market-access latency. It's a richer version of `exchange_sim.py`. |
| [da4089/exsim](https://github.com/da4089/exsim) | Python | A basic exchange simulator for testing trading applications. |
| [robaho/go-trader](https://github.com/robaho/go-trader) | Go | Exchange for algorithmic trading tests, with UDP market data and quote-to-market-data latency benchmarks. |
| [muditbhargava66/High-Frequency-Trading-FPGA-System](https://github.com/muditbhargava66/High-Frequency-Trading-FPGA-System) | Verilog | FPGA trading system with a Vivado flow and testbenches. Useful for comparing hardware-side structure. |
| [FranklineMisango/hft-fpga-accelerator](https://github.com/FranklineMisango/hft-fpga-accelerator) | Verilog | FPGA trading accelerator with a Python simulation component and Zynq synthesis scripts. |
