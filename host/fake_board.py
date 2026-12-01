"""Fake board: answers the board protocol on this PC using the golden model.

Use it to test exchange_sim.py, the PowerShell run scripts and analyze.py
without the Zybo, and to make a sample results CSV for the analysis script.
It is NOT a substitute for hardware results: the tick/cycle fields are
synthetic.

    # terminal 1
    python fake_board.py
    # terminal 2
    python exchange_sim.py --stream s08_risk_position --mode ps --board-ip 127.0.0.1 --host-ip 127.0.0.1

Fault injection, to check that exchange_sim.py counts problems instead of crashing.

Behave like the echo firmware:
    python fake_board.py --echo
Drop 1% of decisions (shows up as timeouts):
    python fake_board.py --drop 0.01
Send a wrong position in 1% of decisions (shows up as mismatches):
    python fake_board.py --corrupt 0.01
Fall back to PS when mode 1 is requested (shows up as mode mismatches):
    python fake_board.py --no-pl
"""

from __future__ import annotations

import argparse
import random
import socket
import time

from golden_model import GoldenModel
from protocol import (BOARD_PORT, CONFIG_LEN, MODE_BENCH, MODE_PL, MODE_PS, MSG_CONFIG,
                      MSG_CONFIG_ACK, MSG_DECISION, MSG_QUOTE, QUOTE_LEN, Decision,
                      config_errors, pack_config, pack_decision, peek_msg_type,
                      unpack_config, unpack_quote)

TIMER_HZ = 666_666_687 / 2
FAKE_PL_CYCLES = 5


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ip", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=BOARD_PORT)
    ap.add_argument("--echo", action="store_true", help="echo every packet back unchanged")
    ap.add_argument("--drop", type=float, default=0.0, help="probability of dropping a decision")
    ap.add_argument("--corrupt", type=float, default=0.0, help="probability of a wrong position")
    ap.add_argument("--no-pl", action="store_true", help="refuse mode 1 (force PS)")
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()

    rng = random.Random(a.seed)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((a.ip, a.port))
    print(f"fake board on {a.ip}:{a.port}" + (" (echo mode)" if a.echo else ""))

    # Separate state for the PS and PL paths
    models = {MODE_PS: GoldenModel(), MODE_PL: GoldenModel()}
    mode = MODE_PS
    n_quotes = 0

    while True:
        data, addr = sock.recvfrom(2048)
        t_rx = time.perf_counter_ns()
        if a.echo:
            sock.sendto(data, addr)
            continue
        mtype = peek_msg_type(data)

        if mtype == MSG_QUOTE and len(data) >= QUOTE_LEN:
            _, seq, q = unpack_quote(data)
            m = models[mode]
            if m.cfg is None:
                print("quote before config: ignored")
                continue
            t0 = time.perf_counter_ns()
            try:
                out = m.decide(q)
            except ValueError as e:
                print(f"seq {seq}: {e}")
                continue
            t1 = time.perf_counter_ns()
            pos = out.position
            if a.corrupt and rng.random() < a.corrupt:
                pos += 1
            d = Decision(MSG_DECISION, seq, out.action, out.reject, out.price, out.qty, pos,
                         mode, int((t1 - t0) * TIMER_HZ / 1e9), 0,
                         FAKE_PL_CYCLES if mode == MODE_PL else 0, 0)
            d = d._replace(t_board_ticks=int((time.perf_counter_ns() - t_rx) * TIMER_HZ / 1e9))
            n_quotes += 1
            if a.drop and rng.random() < a.drop:
                continue
            sock.sendto(pack_decision(d), addr)

        elif mtype == MSG_CONFIG and len(data) >= CONFIG_LEN:
            c = unpack_config(data)
            if c.mode == MODE_BENCH:
                print("mode 99 (micro-benchmarks): nothing to measure on the fake board")
            else:
                errs = config_errors(c.cfg)
                if errs:
                    print(f"config rejected (still ACKed): {errs}")
                else:
                    mode = c.mode if c.mode in (MODE_PS, MODE_PL) else MODE_PS
                    if mode == MODE_PL and a.no_pl:
                        print("mode 1 requested but PL not available: forcing mode 0")
                        mode = MODE_PS
                    for m in models.values():
                        m.configure(c.cfg)
                    if c.reset_state:
                        for m in models.values():
                            m.reset()
                    print(f"config seq=0x{c.seq:08x} mode={mode} reset={c.reset_state} "
                          f"{c.cfg}  (quotes so far: {n_quotes})")
            sock.sendto(pack_config(c.seq, c.mode, c.cfg, bool(c.reset_state),
                                    msg_type=MSG_CONFIG_ACK), addr)
        else:
            print(f"ignored packet: len={len(data)} msg_type={mtype}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
