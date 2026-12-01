"""Exchange simulator: sends a quote stream to the board, checks every decision
against the golden model, and logs round-trip timing.

Writes results/<stream>_<mode>[_runK].csv, one row per quote:
    seq, ts_us, bid_px, bid_sz, ask_px, ask_sz,
    action, reject, price, qty, position,
    g_action, g_reject, g_price, g_qty, g_position,
    match, rtt_ns, t_decision_ticks, t_board_ticks, pl_cycles, mode

Never crashes on bad replies: timeouts, wrong lengths, wrong msg_types and stale
seqs are counted and logged. Exit code 0 only if the config was acknowledged,
every quote got a valid decision in the requested mode, and there were 0
mismatches.

Examples (from host/):
    python exchange_sim.py --stream streams/s08_risk_position.csv --mode ps
    python exchange_sim.py --stream s08_risk_position --mode pl
    python exchange_sim.py --stream s13_latency_run --mode pl --warmup 500 --run 2
    # against fake_board.py on this PC:
    python exchange_sim.py --stream s01_balanced --mode ps --board-ip 127.0.0.1 --host-ip 127.0.0.1
"""

from __future__ import annotations

import argparse
import csv
import socket
import statistics
import sys
import time
from collections import Counter
from pathlib import Path

from gen_streams import STREAMS_DIR, read_stream_csv
from golden_model import GoldenModel
from protocol import (ACT_NONE, BOARD_IP, BOARD_PORT, CONFIG_LEN, DECISION_LEN, HOST_IP, HOST_PORT, MODE_BY_NAME, MSG_CONFIG_ACK, MSG_DECISION, REJECT_BITS, Config, load_config_json, output_str, pack_config, pack_quote, peek_msg_type, peek_seq, unpack_config, unpack_decision)

REPO_DIR = Path(__file__).resolve().parent.parent
RESULTS_DIR = REPO_DIR / "results"

# Separate seq ranges so a late reply to a warm-up quote or a config can never be
# mistaken for a reply to a logged quote.
WARMUP_SEQ_BASE = 0x8000_0000
CONFIG_SEQ_BASE = 0xC000_0000

CSV_COLUMNS = ["seq", "ts_us", "bid_px", "bid_sz", "ask_px", "ask_sz",
               "action", "reject", "price", "qty", "position",
               "g_action", "g_reject", "g_price", "g_qty", "g_position",
               "match", "rtt_ns", "t_decision_ticks", "t_board_ticks", "pl_cycles", "mode"]

# Global-timer frequency for the printed summary only (raw ticks go to the CSV).
# COUNTS_PER_SECOND = CPU clock / 2 = 666666687 / 2.
TIMER_HZ = 666_666_687 / 2


class Link:
    """UDP socket plus counters for everything that can go wrong."""

    def __init__(self, host_ip: str, host_port: int, board_ip: str, board_port: int,
                 timeout_s: float, verbose_limit: int = 10):
        self.board = (board_ip, board_port)
        self.timeout_s = timeout_s
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
        try:
            self.sock.bind((host_ip, host_port))
        except OSError as e:
            raise SystemExit(
                f"cannot bind {host_ip}:{host_port}: {e}\n"
                f"  - is the PC adapter set to {host_ip}? (use --host-ip 0.0.0.0 to bind all)\n"
                f"  - is another exchange_sim/udp_echo_test still running?")
        self.counts = Counter()
        self.verbose_left = verbose_limit

    def log(self, msg: str) -> None:
        if self.verbose_left > 0:
            print("  " + msg)
            self.verbose_left -= 1
            if self.verbose_left == 0:
                print("  (further reply problems are counted but not printed)")

    def send(self, data: bytes) -> None:
        self.sock.sendto(data, self.board)

    def drain(self) -> int:
        """Discard anything already queued (late replies from a previous run)."""
        self.sock.setblocking(False)
        n = 0
        try:
            while True:
                try:
                    self.sock.recvfrom(2048)
                    n += 1
                except ConnectionResetError:
                    continue
        except (BlockingIOError, OSError):
            pass
        finally:
            self.sock.setblocking(True)
        return n

    def wait_reply(self, seq: int, msg_type: int, length: int, t_send_ns: int):
        """Wait for the reply to `seq`.

        Returns (data, t_recv_ns, status), status in
            "ok"      a well-formed reply with the right type, length and seq
            "bad"     a reply to this request with the wrong length/type
            "timeout" nothing usable before the deadline
        Stale replies (right shape, older seq) are counted and skipped.
        """
        deadline = t_send_ns + int(self.timeout_s * 1e9)
        while True:
            remaining = deadline - time.perf_counter_ns()
            if remaining <= 0:
                self.counts["timeout"] += 1
                return None, None, "timeout"
            self.sock.settimeout(remaining / 1e9)
            try:
                data, addr = self.sock.recvfrom(2048)
            except socket.timeout:
                self.counts["timeout"] += 1
                return None, None, "timeout"
            except ConnectionResetError:
                # Windows reports an ICMP port-unreachable on the next recv.
                self.counts["icmp_unreachable"] += 1
                self.log(f"seq {seq}: ICMP port unreachable (is the board app running?)")
                continue
            t_recv = time.perf_counter_ns()

            if addr[0] != self.board[0]:
                self.counts["foreign_sender"] += 1
                self.log(f"seq {seq}: ignored packet from {addr}")
                continue
            got_type, got_seq = peek_msg_type(data), peek_seq(data)
            if len(data) == length and got_type == msg_type:
                if got_seq == seq:
                    return data, t_recv, "ok"
                self.counts["stale"] += 1
                self.log(f"seq {seq}: stale reply for seq {got_seq}, skipped")
                continue
            # Wrong shape: treat it as this request's (bad) reply and move on.
            self.counts["bad_reply"] += 1
            self.log(f"seq {seq}: bad reply len={len(data)} msg_type={got_type} "
                     f"seq={got_seq} (expected len={length} msg_type={msg_type})")
            return data, t_recv, "bad"


def send_config(link: Link, cfg_seq: int, mode: int, cfg: Config, reset: bool,
                tries: int = 3) -> bool:
    pkt = pack_config(cfg_seq, mode, cfg, reset)
    for attempt in range(1, tries + 1):
        t0 = time.perf_counter_ns()
        link.send(pkt)
        data, _, status = link.wait_reply(cfg_seq, MSG_CONFIG_ACK, CONFIG_LEN, t0)
        if status == "ok":
            ack = unpack_config(data)
            if ack.cfg != cfg or ack.mode != mode:
                print(f"  WARNING: CONFIG_ACK differs from what was sent:\n"
                      f"    sent mode={mode} {cfg}\n    ack  mode={ack.mode} {ack.cfg}")
            return True
        print(f"  config attempt {attempt}/{tries}: {status}")
    return False


def resolve_stream(arg: str) -> Path:
    p = Path(arg)
    if p.exists():
        return p
    for cand in (STREAMS_DIR / arg, STREAMS_DIR / f"{arg}.csv"):
        if cand.exists():
            return cand
    raise SystemExit(f"stream not found: {arg} (run gen_streams.py first?)")


def pct(sorted_vals: list[int], p: float) -> int:
    k = min(len(sorted_vals) - 1, max(0, round(p / 100 * (len(sorted_vals) - 1))))
    return sorted_vals[k]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--stream", required=True, help="CSV path, or a name in host/streams/")
    ap.add_argument("--mode", required=True, choices=sorted(MODE_BY_NAME))
    ap.add_argument("--warmup", type=int, default=0, metavar="N",
                    help="send N quotes first (from the start of the stream, unlogged), "
                         "then reset state again")
    ap.add_argument("--run", type=int, metavar="K", help="adds _runK to the output name")
    ap.add_argument("--limit", type=int, metavar="N", help="only send the first N quotes")
    ap.add_argument("--timeout-ms", type=float, default=200.0)
    ap.add_argument("--board-ip", default=BOARD_IP)
    ap.add_argument("--board-port", type=int, default=BOARD_PORT)
    ap.add_argument("--host-ip", default=HOST_IP)
    ap.add_argument("--host-port", type=int, default=HOST_PORT)
    ap.add_argument("--results-dir", type=Path, default=RESULTS_DIR)
    ap.add_argument("--show-mismatches", type=int, default=10, metavar="N")
    a = ap.parse_args()

    stream_path = resolve_stream(a.stream)
    name = stream_path.stem
    mode = MODE_BY_NAME[a.mode]
    cfg = load_config_json(stream_path.with_suffix(".json"))
    quotes = read_stream_csv(stream_path)
    if a.limit:
        quotes = quotes[: a.limit]
    if not quotes:
        raise SystemExit("stream is empty")

    # Golden outputs do not depend on the board, so compute them up front.
    golden = GoldenModel(cfg)
    expected = [golden.decide(q) for q in quotes]
    packets = [pack_quote(seq, q) for seq, q in enumerate(quotes)]

    out_name = f"{name}_{a.mode}" + (f"_run{a.run}" if a.run else "") + ".csv"
    a.results_dir.mkdir(parents=True, exist_ok=True)
    out_path = a.results_dir / out_name

    print(f"stream {name}: {len(quotes)} quotes, mode {a.mode.upper()}, "
          f"board {a.board_ip}:{a.board_port}, host {a.host_ip}:{a.host_port}")
    print(f"config {cfg}")

    link = Link(a.host_ip, a.host_port, a.board_ip, a.board_port, a.timeout_ms / 1000)
    stale = link.drain()
    if stale:
        print(f"  drained {stale} leftover packet(s)")

    cfg_seq = CONFIG_SEQ_BASE
    acked = send_config(link, cfg_seq, mode, cfg, reset=True)
    if not acked:
        print("  WARNING: no CONFIG_ACK; continuing so bad replies get counted, "
              "but this run cannot pass.")

    if a.warmup:
        print(f"warm-up: {a.warmup} quotes")
        warm_counts = Counter()
        for i in range(a.warmup):
            q = quotes[i % len(quotes)]
            seq = WARMUP_SEQ_BASE + i
            t0 = time.perf_counter_ns()
            link.send(pack_quote(seq, q))
            _, _, status = link.wait_reply(seq, MSG_DECISION, DECISION_LEN, t0)
            warm_counts[status] += 1
        print(f"  warm-up replies: {dict(warm_counts)}")
        cfg_seq += 1
        acked = send_config(link, cfg_seq, mode, cfg, reset=True) and acked
        link.drain()
        # Only the logged run counts toward the summary.
        link.counts.clear()

    # ------------------------------------------------------------ timed loop
    replies: list = [None] * len(quotes)
    t_start = time.perf_counter()
    for seq, pkt in enumerate(packets):
        t_send = time.perf_counter_ns()
        link.send(pkt)
        data, t_recv, status = link.wait_reply(seq, MSG_DECISION, DECISION_LEN, t_send)
        if status == "ok":
            replies[seq] = (unpack_decision(data), t_recv - t_send)
    elapsed = time.perf_counter() - t_start

    # ------------------------------------------------------------ compare + log
    rows = []
    mismatches = []
    mode_mismatch = 0
    rtts, dec_ticks, board_ticks, cycles = [], [], [], []
    board_orders, board_rej = 0, Counter()
    for seq, (q, g) in enumerate(zip(quotes, expected)):
        r = replies[seq]
        if r is None:
            rows.append([seq, *q, "", "", "", "", "", *g, 0, "", "", "", "", mode])
            continue
        d, rtt = r
        out = d.output()
        match = int(out == g)
        if not match:
            mismatches.append((seq, q, out, g))
        if d.mode != mode:
            mode_mismatch += 1
        rtts.append(rtt)
        dec_ticks.append(d.t_decision_ticks)
        board_ticks.append(d.t_board_ticks)
        cycles.append(d.pl_cycles)
        if d.action != ACT_NONE:
            board_orders += 1
            for bit, n in REJECT_BITS:
                if d.reject & bit:
                    board_rej[n] += 1
        rows.append([seq, *q, *out, *g, match, rtt, d.t_decision_ticks, d.t_board_ticks,
                     d.pl_cycles, d.mode])

    with out_path.open("w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(CSV_COLUMNS)
        w.writerows(rows)

    # ------------------------------------------------------------ summary
    c = link.counts
    n_ok = len(rtts)
    print(f"\n== {name} [{a.mode.upper()}] ==  {elapsed:.2f} s")
    print(f"  quotes sent      {len(quotes)}")
    print(f"  valid replies    {n_ok}")
    print(f"  timeouts         {c['timeout']}")
    print(f"  bad replies      {c['bad_reply']}   (wrong length / msg_type)")
    print(f"  stale replies    {c['stale']}   (old seq, skipped)")
    if c["icmp_unreachable"] or c["foreign_sender"]:
        print(f"  icmp unreach.    {c['icmp_unreachable']}   foreign sender {c['foreign_sender']}")
    print(f"  mode mismatches  {mode_mismatch}" +
          ("   <-- board answered in a different mode!" if mode_mismatch else ""))
    print(f"  MISMATCHES       {len(mismatches)}")
    rej = " ".join(f"{n}={board_rej[n]}" for _, n in REJECT_BITS if board_rej[n]) or "-"
    print(f"  board orders     {board_orders}   rejects: {rej}")
    if rtts:
        s = sorted(rtts)
        print(f"  L3 rtt (us)      min {s[0]/1e3:.1f}  median {statistics.median(s)/1e3:.1f}  "
              f"p99 {pct(s, 99)/1e3:.1f}  max {s[-1]/1e3:.1f}")
        md = statistics.median(dec_ticks)
        mb = statistics.median(board_ticks)
        print(f"  L2 decision      median {md:.0f} ticks ({md / TIMER_HZ * 1e9:.0f} ns)   "
              f"board rx->tx median {mb:.0f} ticks ({mb / TIMER_HZ * 1e9:.0f} ns)")
        if mode == MODE_BY_NAME["pl"]:
            cs = sorted(set(cycles))
            print(f"  L1 pl_cycles     {'constant ' + str(cs[0]) if len(cs) == 1 else 'NOT constant: ' + str(cs[:10])}")
    for seq, q, out, g in mismatches[: a.show_mismatches]:
        print(f"  mismatch seq {seq}: {q}\n      board  {output_str(out)}\n      golden {output_str(g)}")
    if len(mismatches) > a.show_mismatches:
        print(f"  ... {len(mismatches) - a.show_mismatches} more (see the CSV, match == 0)")
    print(f"  -> {out_path}")

    passed = (acked and n_ok == len(quotes) and not mismatches and not mode_mismatch)
    print("  RESULT: PASS" if passed else "  RESULT: FAIL")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
