"""Run the board's micro-benchmarks and save results/microbench.txt.

    python run_microbench.py

Sends a CONFIG with mode 99. The board prints the report on its UART, sends it back
as MSG_BENCH_REPORT, then sends the CONFIG_ACK. This clears the trading state.
"""

from __future__ import annotations

import argparse
import socket
import sys
import time
from datetime import datetime
from pathlib import Path

from gen_streams import STREAMS_DIR
from protocol import (BOARD_IP, BOARD_PORT, HOST_IP, HOST_PORT, MODE_BENCH, MSG_BENCH_REPORT,
                      load_config_json, pack_config, peek_msg_type, peek_seq)

RESULTS_DIR = Path(__file__).resolve().parent.parent / "results"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--board-ip", default=BOARD_IP)
    ap.add_argument("--host-ip", default=HOST_IP)
    ap.add_argument("--timeout", type=float, default=10.0, help="seconds")
    ap.add_argument("--out", type=Path, default=RESULTS_DIR / "microbench.txt")
    a = ap.parse_args()

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((a.host_ip, HOST_PORT))
    seq = 0xBE000000 | (int(time.time()) & 0xFFFFFF)
    cfg = load_config_json(STREAMS_DIR / "s13_latency_run.json")
    sock.sendto(pack_config(seq, MODE_BENCH, cfg, False), (a.board_ip, BOARD_PORT))

    deadline = time.monotonic() + a.timeout
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            print("no benchmark report: is the new firmware running?")
            return 1
        sock.settimeout(left)
        try:
            data, addr = sock.recvfrom(2048)
        except (socket.timeout, ConnectionResetError):
            continue
        if addr[0] == a.board_ip and peek_msg_type(data) == MSG_BENCH_REPORT \
                and peek_seq(data) == seq:
            break

    text = data[8:].decode("ascii").replace("\r\n", "\n")
    print(text)
    if "BENCH_END" not in text:
        print("report was cut short; not saved")
        return 1
    header = (f"# Micro-benchmarks, {datetime.now():%Y-%m-%d %H:%M}\n"
              "# BENCH,name,iterations,min ns,mean ns,max ns"
              " (raw: timer_overhead is not subtracted)\n")
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(header + text)
    print(f"-> {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
