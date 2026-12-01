"""Generate the test quote streams s01..s13 and the Verilog test vectors.

Per stream this writes:
    host/streams/<name>.csv         ts_us,bid_px,bid_sz,ask_px,ask_sz   (header row)
    host/streams/<name>.json        the config (spec 2.1 fields) + a description
    hw/sim/vectors_<name>.txt       spec 2.4 format: line 1 = config, then one line per
                                    quote with the golden expected outputs. Plain integers,
                                    no comments, no header ($fscanf can't skip them).

Everything is deterministic (fixed seeds), so re-running gives identical files.
Each stream also has a sanity check that its golden outputs actually exercise
what the stream is for (e.g. s07 must reject every order with SIZE only).

Usage:
Generate all streams:
    python gen_streams.py
Generate only the streams whose names start with these prefixes:
    python gen_streams.py --only s04 s08
Skip writing hw/sim/:
    python gen_streams.py --no-vectors
Write hw/sim/vectors_s12_random_fuzz_upto4821.txt (quotes 0..4821), for
replaying a PS/PL disagreement in the testbench (Joint Step C):
    python gen_streams.py --replay s12_random_fuzz --upto 4821
"""

from __future__ import annotations

import argparse
import csv
import random
import sys
from collections import Counter
from pathlib import Path
from typing import Callable

from golden_model import GoldenModel
from protocol import (ACT_BUY, ACT_NONE, ACT_SELL, MASK32, MAX_QTY_LIMIT, MAX_SIZE, REJ_KILL, REJ_POS, REJ_RATE, REJ_SIZE, REJECT_BITS, U32_MAX, Config, Output, Quote, config_errors, load_config_json, quote_errors, save_config_json)

HOST_DIR = Path(__file__).resolve().parent
REPO_DIR = HOST_DIR.parent
STREAMS_DIR = HOST_DIR / "streams"
VECTORS_DIR = REPO_DIR / "hw" / "sim"

BASE_SEED = 520_2026

BIG = 1_000_000
BASE = dict(thresh=77, max_spread=5, order_qty=10, max_order_sz=100,
            max_pos=MAX_QTY_LIMIT, rate_max=BIG, rate_win_us=1000, enable=1)


def cfg(**over) -> Config:
    d = dict(BASE)
    d.update(over)
    return Config(**d)


# ---------------------------------------------------------------- quote helpers
class Book:
    """A simple random-walk price and timestamp source."""

    def __init__(self, rng: random.Random, mid: int = 10_000, ts: int = 1_000):
        self.rng = rng
        self.mid = mid
        self.ts = ts

    def step(self, lo: int = 1, hi: int = 200) -> int:
        self.ts = (self.ts + self.rng.randint(lo, hi)) & MASK32
        self.mid = max(100, self.mid + self.rng.randint(-2, 2))
        return self.ts

    def quote(self, bid_sz: int, ask_sz: int, spread: int | None = None,
              max_spread: int = 5) -> Quote:
        """Quote at the current ts. spread=None -> random 1..max_spread (tradeable)."""
        if spread is None:
            spread = self.rng.randint(1, max_spread)
        bid = self.mid
        return Quote(self.ts, bid, bid_sz, bid + spread, ask_sz)


def sizes_with_ratio(rng: random.Random, r_lo: float, r_hi: float,
                     tot_lo: int = 100, tot_hi: int = 60_000) -> tuple[int, int]:
    """(bid_sz, ask_sz) with imbalance ratio (bid-ask)/(bid+ask) in [r_lo, r_hi]."""
    tot = rng.randint(tot_lo, tot_hi)
    r = rng.uniform(r_lo, r_hi)
    bid = round(tot * (1 + r) / 2)
    bid = min(max(bid, 0), min(tot, MAX_SIZE))
    ask = min(tot - bid, MAX_SIZE)
    return bid, ask


def buy_sizes(rng):
    return sizes_with_ratio(rng, 0.40, 1.0, tot_lo=1, tot_hi=MAX_SIZE)


def sell_sizes(rng):
    a, b = buy_sizes(rng)
    return b, a


def balanced_sizes(rng):
    return sizes_with_ratio(rng, -0.25, 0.25)


def strong_sizes(rng):
    return buy_sizes(rng) if rng.random() < 0.5 else sell_sizes(rng)


# ---------------------------------------------------------------- streams
# Each builder returns (config, quotes, description).

def s01_balanced(rng):
    c = cfg()
    b = Book(rng)
    qs = []
    for i in range(1000):
        b.step()
        if i % 50 == 0:
            # Exact balance.
            bs = as_ = rng.randint(1, MAX_SIZE)
        elif i % 50 == 1:
            bs, as_ = 1, 1
        else:
            bs, as_ = balanced_sizes(rng)
        qs.append(b.quote(bs, as_))
    return c, qs, "Balanced book (|imbalance| <= 0.25 < 77/256): no trades."


def s02_buy_signal(rng):
    c = cfg()
    b = Book(rng)
    qs = []
    for _ in range(1000):
        b.step()
        qs.append(b.quote(*buy_sizes(rng)))
    return c, qs, "bid_sz >> ask_sz: every quote is a BUY at the ask, all accepted."


def s03_sell_signal(rng):
    # Large ORDER_QTY: position reaches about -1.05e9, close to the 2^30 MAX_POS,
    # which exercises wide arithmetic without triggering a reject.
    c = cfg(order_qty=1 << 20, max_order_sz=1 << 20)
    b = Book(rng)
    qs = []
    for _ in range(1000):
        b.step()
        qs.append(b.quote(*sell_sizes(rng)))
    return c, qs, ("ask_sz >> bid_sz: every quote is a SELL at the bid, all accepted; "
                   "ORDER_QTY=2^20 drives position near -2^30.")


def s04_threshold_edges(rng):
    # With THRESH=77, imb*256 == 77*tot requires tot = 512m, imb = 154m,
    # i.e. bid_sz = 333m, ask_sz = 179m (m = 1..196 keeps sizes <= 65535).
    c = cfg()
    b = Book(rng)
    qs = []
    ms = [1, 2, 3, 196] + rng.sample(range(4, 196), 46)
    for m in ms:
        hi, lo = 333 * m, 179 * m
        # Expected results, in order: equality -> NONE, then BUY, NONE, BUY, NONE.
        variants = [
            (hi, lo),
            (hi + 1, lo),
            (hi - 1, lo),
            (hi, lo - 1),
            (hi, lo + 1),
        ]
        # The mirrored sizes test the SELL side.
        variants += [(a, bb) for (bb, a) in variants]
        for bs, as_ in variants:
            b.step()
            qs.append(b.quote(bs, as_))
    return c, qs, ("Exact threshold boundary: imb*256 == THRESH*tot (no trade) and "
                   "+-1 size steps either side, BUY and SELL sides.")


def s05_wide_spread(rng):
    c = cfg()
    b = Book(rng)
    qs = []
    ms = c.max_spread
    for i in range(1000):
        b.step()
        k = i % 10
        if k == 0:
            # Boundary: trades.
            spread = ms
        elif k == 1:
            # Boundary: blocked.
            spread = ms + 1
        elif k == 2:
            spread = rng.randint(ms + 1, 1 << 31)
        else:
            spread = rng.randint(ms + 1, ms + 50)
        qs.append(b.quote(*strong_sizes(rng), spread=spread))
    return c, qs, ("Strong imbalance with spread > MAX_SPREAD: blocked. Every 10th quote "
                   "has spread == MAX_SPREAD (trades) and one has MAX_SPREAD+1.")


def s06_invalid_quotes(rng):
    c = cfg()
    b = Book(rng)
    qs = []
    for i in range(600):
        ts = b.step()
        k = i % 6
        # Locked book.
        if k == 0:
            px = b.mid
            qs.append(Quote(ts, px, *_pair(strong_sizes(rng), px)))
        # Crossed by a little.
        elif k == 1:
            bs, as_ = strong_sizes(rng)
            qs.append(Quote(ts, b.mid, bs, b.mid - rng.randint(1, 5), as_))
        # Crossed by a lot.
        elif k == 2:
            bs, as_ = strong_sizes(rng)
            qs.append(Quote(ts, b.mid + rng.randint(1000, 1 << 30), bs, b.mid, as_))
        # Both sizes zero, tradeable spread.
        elif k == 3:
            qs.append(b.quote(0, 0))
        # Zero sizes and crossed.
        elif k == 4:
            qs.append(Quote(ts, b.mid, 0, b.mid - 1, 0))
        # Extreme prices.
        else:
            choice = i // 6 % 3
            if choice == 0:
                qs.append(Quote(ts, U32_MAX, MAX_SIZE, 0, 0))
            elif choice == 1:
                qs.append(Quote(ts, 0, MAX_SIZE, 0, 0))
            else:
                qs.append(Quote(ts, U32_MAX, 0, U32_MAX, MAX_SIZE))
    return c, qs, "Locked (ask == bid), crossed (ask < bid) and zero-size quotes: no trades."


def _pair(sizes, px):
    bs, as_ = sizes
    return bs, px, as_


def s07_risk_size(rng):
    c = cfg(order_qty=101, max_order_sz=100)
    b = Book(rng)
    qs = []
    for i in range(500):
        b.step()
        qs.append(b.quote(*(balanced_sizes(rng) if i % 4 == 3 else strong_sizes(rng))))
    return c, qs, "ORDER_QTY 101 > MAX_ORDER_SZ 100: every order rejected with SIZE only."


def s08_risk_position(rng):
    c = cfg(max_pos=50, order_qty=10)
    b = Book(rng)
    qs = []

    def add(n, sizes_fn):
        for _ in range(n):
            b.step()
            qs.append(b.quote(*sizes_fn(rng)))

    # 5 accepted up to +50, then POSITION rejects.
    add(30, buy_sizes)
    add(20, balanced_sizes)
    # Down to -50, then POSITION rejects.
    add(120, sell_sizes)
    add(30, buy_sizes)
    # Random mix.
    for _ in range(400):
        b.step()
        r = rng.random()
        fn = buy_sizes if r < 0.4 else sell_sizes if r < 0.8 else balanced_sizes
        qs.append(b.quote(*fn(rng)))
    return c, qs, ("MAX_POS 50, ORDER_QTY 10: BUY to +50 then POSITION rejects, SELL to -50 "
                   "then rejects, then a random mix.")


def s09_risk_rate(rng):
    c = cfg(rate_max=3, rate_win_us=1000)
    b = Book(rng)
    qs = []
    for burst in range(60):
        sizes_fn = buy_sizes if burst % 2 == 0 else sell_sizes
        if burst % 3 == 2:
            # Slow burst: signals every 150..250 us, so windows roll over mid-burst.
            for _ in range(12):
                b.step(150, 250)
                qs.append(b.quote(*sizes_fn(rng)))
        else:
            # Fast burst: 8 signals within ~400 us -> 3 accepted, 5 RATE rejects.
            for j in range(8):
                b.step(20, 50)
                qs.append(b.quote(*sizes_fn(rng)))
                if j % 3 == 1:
                    b.step(1, 10)
                    qs.append(b.quote(*balanced_sizes(rng)))
        # Gap: the next burst opens a fresh window.
        b.step(1200, 3000)
        qs.append(b.quote(*balanced_sizes(rng)))
    return c, qs, ("RATE_MAX 3 per 1000 us: bursts of signals get RATE rejects inside a "
                   "window, then orders are accepted again in the next window.")


def s10_kill_switch(rng):
    c = cfg(enable=0)
    b = Book(rng)
    qs = []
    for i in range(500):
        b.step()
        qs.append(b.quote(*(balanced_sizes(rng) if i % 4 == 3 else strong_sizes(rng))))
    return c, qs, "ENABLE = 0: every order rejected with KILL only."


def s11_ts_wrap(rng):
    c = cfg(rate_max=3, rate_win_us=200)
    b = Book(rng, ts=0xFFFFFF00)
    qs = []
    # Deterministic phase: a signal every 20 us from 0xFFFFFF00 across the wrap.
    # A window opens at 0xFFFFFFC8 and is still open after ts wraps to 0x04, 0x18...
    for i in range(40):
        ts = (0xFFFFFF00 + 20 * i) & MASK32
        b.ts = ts
        qs.append(b.quote(*(buy_sizes(rng) if i % 2 == 0 else sell_sizes(rng))))
    # Random phase that wraps a second time, forcing quotes at exactly
    # 0xFFFFFFFF and 0x00000000.
    b.ts = 0xFFFFFE00
    seen_ff, seen_zero = False, False
    for i in range(560):
        b.step(5, 40)
        if not seen_ff and b.ts > 0xFFFFFFF8:
            b.ts = 0xFFFFFFFF
            seen_ff = True
        elif seen_ff and not seen_zero and b.ts < 0x100:
            b.ts = 0
            seen_zero = True
        r = rng.random()
        fn = buy_sizes if r < 0.4 else sell_sizes if r < 0.8 else balanced_sizes
        qs.append(b.quote(*fn(rng)))
    return c, qs, ("ts_us starts at 0xFFFFFF00 and wraps past 0 (twice), with "
                   "RATE_MAX 3 per 200 us: windows must span the wrap correctly.")


def _random_quote(rng: random.Random, b: Book) -> Quote:
    """Broad-coverage random quote for the fuzz stream."""
    r = rng.random()
    # Timestamp jumps backwards.
    if r < 0.01:
        b.ts = (b.ts - rng.randint(1, 5000)) & MASK32
    # Huge forward jump (often wraps).
    elif r < 0.02:
        b.ts = (b.ts + rng.randint(1 << 20, 1 << 32)) & MASK32
    # Same timestamp as the previous quote.
    elif r < 0.10:
        b.step(0, 0)
    elif r < 0.85:
        b.step(1, 300)
    else:
        b.step(500, 3000)

    r = rng.random()
    if r < 0.40:
        bs, as_ = rng.randint(0, MAX_SIZE), rng.randint(0, MAX_SIZE)
    elif r < 0.55:
        bs, as_ = rng.randint(0, 10), rng.randint(0, 10)
    elif r < 0.65:
        bs, as_ = rng.choice([0, 1, MAX_SIZE]), rng.choice([0, 1, MAX_SIZE])
    elif r < 0.80:
        bs, as_ = balanced_sizes(rng)
    else:
        bs, as_ = strong_sizes(rng)

    r = rng.random()
    # Extreme prices.
    if r < 0.03:
        bid = rng.choice([0, 1, U32_MAX - 10, U32_MAX])
        ask = min(U32_MAX, bid + rng.randint(-3, 8)) if bid > 3 else bid + rng.randint(0, 8)
        return Quote(b.ts, bid, bs, max(ask, 0), as_)
    spread = rng.randint(1, 5) if rng.random() < 0.6 else rng.randint(-3, 12)
    return Quote(b.ts, b.mid, bs, b.mid + spread, as_)


def s12_random_fuzz(rng):
    c = cfg(max_pos=100, rate_max=3, rate_win_us=1000)
    b = Book(rng)
    qs = [_random_quote(rng, b) for _ in range(10_000)]
    return c, qs, ("10,000 random quotes (sizes, spreads incl. crossed, extreme prices, "
                   "repeated/backward/huge ts jumps) with tight risk limits.")


def s13_latency_run(rng):
    c = cfg(max_pos=100, rate_max=3, rate_win_us=1000)
    b = Book(rng)
    qs = []
    for _ in range(12_000):
        r = rng.random()
        if r < 0.15:
            qs.append(_random_quote(rng, b))
            continue
        b.step(1, 300)
        if r < 0.45:
            qs.append(b.quote(*balanced_sizes(rng)))
        elif r < 0.65:
            qs.append(b.quote(*buy_sizes(rng)))
        elif r < 0.85:
            qs.append(b.quote(*sell_sizes(rng)))
        elif r < 0.95:
            qs.append(b.quote(*strong_sizes(rng), spread=rng.randint(6, 100)))
        else:
            qs.append(b.quote(0, 0))
    return c, qs, "12,000-quote mix of every behaviour, for latency runs (use --warmup 500)."


STREAMS: list[Callable] = [
    s01_balanced, s02_buy_signal, s03_sell_signal, s04_threshold_edges, s05_wide_spread,
    s06_invalid_quotes, s07_risk_size, s08_risk_position, s09_risk_rate, s10_kill_switch,
    s11_ts_wrap, s12_random_fuzz, s13_latency_run,
]


# ---------------------------------------------------------------- golden run + checks
def run_golden(c: Config, qs: list[Quote]) -> tuple[list[Output], list[tuple[int, int]]]:
    """Golden outputs, plus (win_start, win_count) after each quote (for checks)."""
    m = GoldenModel(c)
    outs, wins = [], []
    for q in qs:
        outs.append(m.decide(q))
        wins.append((m.win_start, m.win_count))
    return outs, wins


class CheckError(Exception):
    pass


def require(cond: bool, msg: str):
    if not cond:
        raise CheckError(msg)


def check_stream(name: str, c: Config, qs, outs: list[Output], wins) -> None:
    orders = [o for o in outs if o.action != ACT_NONE]
    acc = [o for o in orders if o.reject == 0]
    rej = [o for o in orders if o.reject != 0]

    # Universal invariants.
    for o in outs:
        require(abs(o.position) <= c.max_pos, f"position {o.position} beyond MAX_POS")
        require(-(1 << 31) <= o.position < (1 << 31), "position outside int32")
        if o.action == ACT_NONE:
            require(o == Output(0, 0, 0, 0, o.position), "NONE must have zero fields")

    key = name[:3]
    if key == "s01":
        require(not orders, "s01 must have no orders")
    elif key == "s02":
        require(all(o.action == ACT_BUY and o.reject == 0 for o in outs), "s02: all accepted BUY")
        require(all(o.price == q.ask_px for o, q in zip(outs, qs)), "s02: price == ask")
    elif key == "s03":
        require(all(o.action == ACT_SELL and o.reject == 0 for o in outs), "s03: all accepted SELL")
        require(all(o.price == q.bid_px for o, q in zip(outs, qs)), "s03: price == bid")
    elif key == "s04":
        n_eq = sum(1 for q, o in zip(qs, outs)
                   if (q.bid_sz - q.ask_sz) * 256 in (c.thresh * (q.bid_sz + q.ask_sz),
                                                      -c.thresh * (q.bid_sz + q.ask_sz))
                   and o.action != ACT_NONE)
        require(n_eq == 0, "s04: equality must not trade")
        require(len(orders) == len(outs) * 2 // 5, "s04: 4 of every 10 variants trade")
        require(not rej, "s04: no rejects expected")
    elif key == "s05":
        for q, o in zip(qs, outs):
            wide = q.ask_px - q.bid_px > c.max_spread
            require((o.action == ACT_NONE) == wide, "s05: trade iff spread <= MAX_SPREAD")
    elif key == "s06":
        require(not orders, "s06 must have no orders")
    elif key == "s07":
        require(orders and all(o.reject == REJ_SIZE for o in orders), "s07: every order SIZE only")
    elif key == "s08":
        require(any(o.reject == REJ_POS for o in orders), "s08: needs POSITION rejects")
        require(max(o.position for o in outs) == c.max_pos, "s08: reaches +MAX_POS")
        require(min(o.position for o in outs) == -c.max_pos, "s08: reaches -MAX_POS")
        require(all(o.reject in (0, REJ_POS) for o in orders), "s08: only POSITION rejects")
    elif key == "s09":
        require(any(o.reject == REJ_RATE for o in orders), "s09: needs RATE rejects")
        first_rate = next(i for i, o in enumerate(outs) if o.reject & REJ_RATE)
        require(any(o.action != ACT_NONE and o.reject == 0 for o in outs[first_rate:]),
                "s09: orders must be accepted again after a RATE reject")
        require(all(o.reject in (0, REJ_RATE) for o in orders), "s09: only RATE rejects")
    elif key == "s10":
        require(orders and all(o.reject == REJ_KILL for o in orders), "s10: every order KILL only")
    elif key == "s11":
        # RATE reject on a post-wrap quote inside a window that opened before the wrap...
        cross = [i for i, (q, o, (ws, _)) in enumerate(zip(qs, outs, wins))
                 if o.reject & REJ_RATE and q.ts_us < 0x10000 and ws > 0xFFFF0000]
        require(cross, "s11: needs a RATE reject inside a window spanning the wrap")
        # ...and later an accepted order in a window that opened after the wrap.
        require(any(o.action != ACT_NONE and o.reject == 0 and ws < 0x10000
                    for o, (ws, _) in list(zip(outs, wins))[cross[0]:]),
                "s11: needs an accepted order after the wrap")
    elif key in ("s12", "s13"):
        require(len(outs) >= 10_000, f"{key}: >= 10,000 quotes")
        bits = Counter()
        for o in orders:
            for bit, n in REJECT_BITS:
                if o.reject & bit:
                    bits[n] += 1
        require(acc and bits["POSITION"] and bits["RATE"], f"{key}: needs accepts, POS, RATE")


# ---------------------------------------------------------------- writers
def write_stream_csv(path: Path, qs: list[Quote]) -> None:
    with path.open("w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["ts_us", "bid_px", "bid_sz", "ask_px", "ask_sz"])
        w.writerows(qs)


def read_stream_csv(path: Path) -> list[Quote]:
    with Path(path).open(newline="") as f:
        r = csv.DictReader(f)
        qs = [Quote(int(row["ts_us"]), int(row["bid_px"]), int(row["bid_sz"]),
                    int(row["ask_px"]), int(row["ask_sz"])) for row in r]
    for i, q in enumerate(qs):
        errs = quote_errors(q)
        if errs:
            raise ValueError(f"{path} row {i}: {errs}")
    return qs


def write_vectors(path: Path, c: Config, qs: list[Quote], outs: list[Output]) -> None:
    with path.open("w", newline="") as f:
        f.write(" ".join(str(v) for v in c) + "\n")
        for q, o in zip(qs, outs):
            f.write(" ".join(str(v) for v in (*q, *o)) + "\n")


def summarize(outs: list[Output]) -> str:
    orders = [o for o in outs if o.action != ACT_NONE]
    buys = sum(o.action == ACT_BUY for o in orders)
    sells = sum(o.action == ACT_SELL for o in orders)
    acc = sum(o.reject == 0 for o in orders)
    bits = Counter(n for o in orders for bit, n in REJECT_BITS if o.reject & bit)
    rej = " ".join(f"{n}={bits[n]}" for _, n in REJECT_BITS if bits[n])
    return (f"{len(outs):6d} quotes  {len(orders):6d} orders (B {buys}, S {sells})  "
            f"{acc:6d} accepted  rejects: {rej or '-'}")


# ---------------------------------------------------------------- main
def generate(only: list[str] | None, vectors: bool) -> int:
    STREAMS_DIR.mkdir(parents=True, exist_ok=True)
    if vectors:
        VECTORS_DIR.mkdir(parents=True, exist_ok=True)
    failed = 0
    for idx, builder in enumerate(STREAMS, start=1):
        name = builder.__name__
        if only and not any(name.startswith(p) for p in only):
            continue
        rng = random.Random(BASE_SEED + idx)
        c, qs, desc = builder(rng)
        errs = config_errors(c)
        if errs:
            raise SystemExit(f"{name}: config range error {errs}")
        for i, q in enumerate(qs):
            errs = quote_errors(q)
            if errs:
                raise SystemExit(f"{name}: quote {i} range error {errs}")
        outs, wins = run_golden(c, qs)
        try:
            check_stream(name, c, qs, outs, wins)
            status = "ok  "
        except CheckError as e:
            status = "FAIL"
            failed += 1
            print(f"  !! {name}: {e}", file=sys.stderr)

        write_stream_csv(STREAMS_DIR / f"{name}.csv", qs)
        save_config_json(STREAMS_DIR / f"{name}.json", c, {"description": desc})
        if vectors:
            write_vectors(VECTORS_DIR / f"vectors_{name}.txt", c, qs, outs)
        print(f"[{status}] {name:22s} {summarize(outs)}")
    print(f"streams -> {STREAMS_DIR}")
    if vectors:
        print(f"vectors -> {VECTORS_DIR}")
    return failed


def replay(stream: str, upto: int) -> None:
    csv_path = Path(stream)
    if not csv_path.exists():
        csv_path = STREAMS_DIR / (stream if stream.endswith(".csv") else stream + ".csv")
    name = csv_path.stem
    c = load_config_json(csv_path.with_suffix(".json"))
    qs = read_stream_csv(csv_path)
    if not 0 <= upto < len(qs):
        raise SystemExit(f"--upto {upto} out of range (stream has {len(qs)} quotes)")
    qs = qs[: upto + 1]
    outs, _ = run_golden(c, qs)
    VECTORS_DIR.mkdir(parents=True, exist_ok=True)
    out = VECTORS_DIR / f"vectors_{name}_upto{upto}.txt"
    write_vectors(out, c, qs, outs)
    print(f"wrote {out} ({len(qs)} quotes; last = seq {upto})")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", nargs="+", metavar="PREFIX", help="only streams starting with these")
    ap.add_argument("--no-vectors", action="store_true", help="don't write hw/sim/vectors_*.txt")
    ap.add_argument("--replay", metavar="STREAM", help="write a replay vector file for STREAM")
    ap.add_argument("--upto", type=int, help="with --replay: last seq to include")
    a = ap.parse_args()
    if a.replay:
        if a.upto is None:
            ap.error("--replay needs --upto SEQ")
        replay(a.replay, a.upto)
        return 0
    return 1 if generate(a.only, not a.no_vectors) else 0


if __name__ == "__main__":
    raise SystemExit(main())
