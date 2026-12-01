"""host-side UDP echo test.

Sends N short datagrams to the board's UDP port and prints each echo with its
round-trip time. Run while the board runs the J1 UDP echo firmware.

Send 10 echoes to 192.168.1.10:5001, or 100 with --count:
    python udp_echo_test.py
    python udp_echo_test.py --count 100

The socket is bound to 192.168.1.100:6001 and : 6001 is the port the
Windows firewall rule allows. On timeouts, check the firewall rule first, then
Wireshark (filter: udp.port == 5001).
"""

from __future__ import annotations

import argparse
import socket
import statistics
import time

from protocol import BOARD_IP, BOARD_PORT, HOST_IP, HOST_PORT


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--count", type=int, default=10)
    ap.add_argument("--board-ip", default=BOARD_IP)
    ap.add_argument("--board-port", type=int, default=BOARD_PORT)
    ap.add_argument("--host-ip", default=HOST_IP)
    ap.add_argument("--host-port", type=int, default=HOST_PORT)
    ap.add_argument("--timeout", type=float, default=1.0, help="seconds per echo")
    a = ap.parse_args()

    board = (a.board_ip, a.board_port)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.bind((a.host_ip, a.host_port))
    except OSError as e:
        print(f"cannot bind {a.host_ip}:{a.host_port}: {e}")
        print("  is the PC Ethernet adapter set to the static IP? (or use --host-ip 0.0.0.0)")
        return 2
    s.settimeout(a.timeout)

    ok, rtts = 0, []
    for i in range(a.count):
        msg = f"hello {i}".encode()
        t0 = time.perf_counter_ns()
        s.sendto(msg, board)
        try:
            while True:
                data, src = s.recvfrom(1500)
                if src[0] == a.board_ip:
                    break
        except socket.timeout:
            print(f"{i:3d}: timeout")
            continue
        except ConnectionResetError:
            print(f"{i:3d}: ICMP port unreachable (board app not listening on {a.board_port}?)")
            continue
        us = (time.perf_counter_ns() - t0) / 1000
        good = data == msg
        ok += good
        rtts.append(us)
        print(f"{i:3d}: {data!r:20s} {us:8.1f} us" + ("" if good else "   <-- payload differs"))

    print(f"\n{ok}/{a.count} echoes returned intact")
    if rtts:
        print(f"rtt us: min {min(rtts):.1f}  median {statistics.median(rtts):.1f}  max {max(rtts):.1f}")
    if ok < a.count:
        print("missing echoes: check the firewall rule for inbound UDP 6001, then Wireshark")
    return 0 if ok == a.count else 1


if __name__ == "__main__":
    raise SystemExit(main())
