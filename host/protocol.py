"""Wire protocol shared by the host scripts and the board firmware.

This file MUST match sw/hft_app/src/protocol.h exactly

All fields are little-endian 32-bit integers. Both the Cortex-A9 and x86 are
little-endian, so neither side byte-swaps. Every field is 4 bytes wide, so the
C structs have no padding.

    Quote    (host -> board, UDP 5001)  32 bytes  8 x u32
    Config   (host -> board, UDP 5001)  48 bytes  12 x u32
    ConfigAck(board -> host)            48 bytes  same layout as Config, msg_type = 3
    Decision (board -> host)            48 bytes  6 x u32, 1 x i32 (position), 5 x u32
"""

from __future__ import annotations

import json
import struct
from pathlib import Path
from typing import NamedTuple

# ---------------------------------------------------------------- network
BOARD_IP = "192.168.1.10"
# The board listens for quotes and configs on this port.
BOARD_PORT = 5001
HOST_IP = "192.168.1.100"
# The host listens for replies on this port
HOST_PORT = 6001

# ---------------------------------------------------------------- constants
MSG_QUOTE = 1
MSG_CONFIG = 2
MSG_CONFIG_ACK = 3
MSG_DECISION = 4
# Reply to a mode 99 CONFIG: msg_type, seq, then the benchmark report as plain text.
MSG_BENCH_REPORT = 5

ACT_NONE = 0
ACT_BUY = 1
ACT_SELL = 2
ACTION_NAMES = {ACT_NONE: "NONE", ACT_BUY: "BUY", ACT_SELL: "SELL"}

REJ_SIZE = 1 << 0
REJ_POS = 1 << 1
REJ_RATE = 1 << 2
REJ_KILL = 1 << 3
REJECT_BITS = [(REJ_SIZE, "SIZE"), (REJ_POS, "POSITION"), (REJ_RATE, "RATE"), (REJ_KILL, "KILL")]

MODE_PS = 0
MODE_PL = 1
# PS decisions plus CPU performance counters; a CONFIG with mode 98 returns the totals.
MODE_PROFILE = 2
MODE_PROFILE_REPORT = 98
# A CONFIG with this mode triggers the micro-benchmarks on the board.
MODE_BENCH = 99
MODE_BY_NAME = {"ps": MODE_PS, "pl": MODE_PL, "profile": MODE_PROFILE}

U32_MAX = 0xFFFFFFFF
MASK32 = 0xFFFFFFFF

# Range rules (spec 2.1). All three implementations rely on these.
# Upper limit for bid_sz and ask_sz.
MAX_SIZE = 65535
# Upper limit for ORDER_QTY, MAX_ORDER_SZ and MAX_POS.
MAX_QTY_LIMIT = 1 << 30
MAX_THRESH = 255

# ---------------------------------------------------------------- formats
# Quote: msg_type seq ts_us bid_px bid_sz ask_px ask_sz reserved
QUOTE_FMT = "<8I"
# Config: msg_type seq mode thresh max_spread order_qty max_order_sz
# max_pos rate_max rate_win_us enable reset_state
CONFIG_FMT = "<12I"
# Decision: msg_type seq action reject price qty position (the only i32)
# mode t_decision_ticks t_board_ticks pl_cycles reserved
DECISION_FMT = "<6Ii5I"

QUOTE_STRUCT = struct.Struct(QUOTE_FMT)
CONFIG_STRUCT = struct.Struct(CONFIG_FMT)
DECISION_STRUCT = struct.Struct(DECISION_FMT)

QUOTE_LEN = QUOTE_STRUCT.size
CONFIG_LEN = CONFIG_STRUCT.size
DECISION_LEN = DECISION_STRUCT.size

assert QUOTE_LEN == 32 and CONFIG_LEN == 48 and DECISION_LEN == 48


# ---------------------------------------------------------------- records
class Quote(NamedTuple):
    ts_us: int
    bid_px: int
    bid_sz: int
    ask_px: int
    ask_sz: int


class Config(NamedTuple):
    thresh: int
    max_spread: int
    order_qty: int
    max_order_sz: int
    max_pos: int
    rate_max: int
    rate_win_us: int
    enable: int


CONFIG_FIELDS = list(Config._fields)
QUOTE_FIELDS = list(Quote._fields)


class Output(NamedTuple):
    """The five decision fields that the golden model, C and Verilog must agree on."""
    action: int
    reject: int
    price: int
    qty: int
    position: int


class Decision(NamedTuple):
    msg_type: int
    seq: int
    action: int
    reject: int
    price: int
    qty: int
    position: int
    mode: int
    t_decision_ticks: int
    t_board_ticks: int
    pl_cycles: int
    reserved: int

    def output(self) -> Output:
        return Output(self.action, self.reject, self.price, self.qty, self.position)


class ConfigMsg(NamedTuple):
    msg_type: int
    seq: int
    mode: int
    cfg: Config
    reset_state: int


# ---------------------------------------------------------------- pack / unpack
def pack_quote(seq: int, q: Quote) -> bytes:
    return QUOTE_STRUCT.pack(MSG_QUOTE, seq & MASK32, q.ts_us, q.bid_px, q.bid_sz,
                             q.ask_px, q.ask_sz, 0)


def unpack_quote(data: bytes) -> tuple[int, int, Quote]:
    """Returns (msg_type, seq, quote)."""
    f = QUOTE_STRUCT.unpack_from(data)
    return f[0], f[1], Quote(*f[2:7])


def pack_config(seq: int, mode: int, cfg: Config, reset_state: bool,
                msg_type: int = MSG_CONFIG) -> bytes:
    return CONFIG_STRUCT.pack(msg_type, seq & MASK32, mode, *cfg, 1 if reset_state else 0)


def unpack_config(data: bytes) -> ConfigMsg:
    f = CONFIG_STRUCT.unpack_from(data)
    return ConfigMsg(f[0], f[1], f[2], Config(*f[3:11]), f[11])


def pack_decision(d: Decision) -> bytes:
    return DECISION_STRUCT.pack(*d)


def unpack_decision(data: bytes) -> Decision:
    return Decision(*DECISION_STRUCT.unpack_from(data))


def peek_msg_type(data: bytes) -> int | None:
    return struct.unpack_from("<I", data)[0] if len(data) >= 4 else None


def peek_seq(data: bytes) -> int | None:
    return struct.unpack_from("<I", data, 4)[0] if len(data) >= 8 else None


# ---------------------------------------------------------------- range rules
def config_errors(cfg: Config) -> list[str]:
    errs = []
    for name, v in cfg._asdict().items():
        if not isinstance(v, int) or not 0 <= v <= U32_MAX:
            errs.append(f"{name}={v!r} is not a u32")
    if cfg.thresh > MAX_THRESH:
        errs.append(f"thresh={cfg.thresh} > {MAX_THRESH}")
    for name in ("order_qty", "max_order_sz", "max_pos"):
        v = getattr(cfg, name)
        if isinstance(v, int) and v > MAX_QTY_LIMIT:
            errs.append(f"{name}={v} > 2^30")
    return errs


def quote_errors(q: Quote) -> list[str]:
    errs = []
    for name, v in q._asdict().items():
        if not isinstance(v, int) or not 0 <= v <= U32_MAX:
            errs.append(f"{name}={v!r} is not a u32")
    for name in ("bid_sz", "ask_sz"):
        v = getattr(q, name)
        if isinstance(v, int) and v > MAX_SIZE:
            errs.append(f"{name}={v} > {MAX_SIZE}")
    return errs


# ---------------------------------------------------------------- helpers
def reject_str(reject: int) -> str:
    if reject == 0:
        return "-"
    names = [n for bit, n in REJECT_BITS if reject & bit]
    extra = reject & ~0xF
    if extra:
        names.append(f"0x{extra:x}?")
    return "|".join(names)


def action_str(action: int) -> str:
    return ACTION_NAMES.get(action, f"?{action}")


def output_str(o: Output) -> str:
    return (f"{action_str(o.action):4s} rej={reject_str(o.reject):13s} "
            f"px={o.price} qty={o.qty} pos={o.position}")


def load_config_json(path: str | Path) -> Config:
    d = json.loads(Path(path).read_text())
    missing = [k for k in CONFIG_FIELDS if k not in d]
    if missing:
        raise ValueError(f"{path}: missing config keys {missing}")
    cfg = Config(**{k: int(d[k]) for k in CONFIG_FIELDS})
    errs = config_errors(cfg)
    if errs:
        raise ValueError(f"{path}: config violates range rules: {errs}")
    return cfg


def save_config_json(path: str | Path, cfg: Config, extra: dict | None = None) -> None:
    d = cfg._asdict()
    if extra:
        d.update(extra)
    Path(path).write_text(json.dumps(d, indent=2) + "\n")
