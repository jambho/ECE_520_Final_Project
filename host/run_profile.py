"""Find where the C function's time goes, and save results/profile.txt.

    python run_profile.py

Runs s13_latency_run in profile mode (PS decisions plus CPU performance counters), then
asks the board for the totals (CONFIG mode 98). analyze.py turns them into a table and plot.
"""

from __future__ import annotations

import socket
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from gen_streams import STREAMS_DIR
from protocol import (BOARD_IP, BOARD_PORT, HOST_IP, HOST_PORT, MODE_PROFILE_REPORT,
                      MSG_BENCH_REPORT, load_config_json, pack_config, peek_msg_type, peek_seq)

HERE = Path(__file__).resolve().parent
RESULTS_DIR = HERE.parent / "results"
STREAM = "s13_latency_run"


def main() -> int:
    run = subprocess.run([sys.executable, str(HERE / "exchange_sim.py"), "--stream", STREAM,
                          "--mode", "profile", "--warmup", "500", "--timeout-ms", "2000"],
                         cwd=HERE)
    if run.returncode:
        print("the profile run failed, so no report was saved")
        return 1

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((HOST_IP, HOST_PORT))
    seq = 0xBF000000 | (int(time.time()) & 0xFFFFFF)
    cfg = load_config_json(STREAMS_DIR / f"{STREAM}.json")
    sock.sendto(pack_config(seq, MODE_PROFILE_REPORT, cfg, False), (BOARD_IP, BOARD_PORT))

    deadline = time.monotonic() + 10
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            print("no report: is the new firmware running?")
            return 1
        sock.settimeout(left)
        try:
            data, addr = sock.recvfrom(2048)
        except (socket.timeout, ConnectionResetError):
            continue
        if addr[0] == BOARD_IP and peek_msg_type(data) == MSG_BENCH_REPORT \
                and peek_seq(data) == seq:
            break

    text = data[8:].decode("ascii").replace("\r\n", "\n")
    print(text)
    if "PROFILE_END" not in text:
        print("report was cut short; not saved")
        return 1
    header = (f"# CPU profile of sw_decide, {datetime.now():%Y-%m-%d %H:%M}\n"
              "# COUNT,name,calls,cycles,instructions,wrong branch guesses,instruction misses,"
              "data misses,instruction stall cycles,data stall cycles (all totals)\n"
              "# STAGE,name,calls,strategy,window,risk,output (total cycles)\n")
    out = RESULTS_DIR / "profile.txt"
    out.write_text(header + text)
    print(f"-> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
