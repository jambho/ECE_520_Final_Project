"""Golden model: a literal Python implementation of the behavioural spec (section 2.1).

The C baseline (strategy_sw.c) and the Verilog core (hft_core.v) must agree with
this model bit-for-bit. Only use integer arithmetic, avoid division and floating point.

Python integers are unbounded, so the one place where the spec relies on 32-bit
wrap-around, (ts_us - win_start) mod 2^32, is masked explicitly.

Run this file directly to check the model against hand-computed cases:
    python golden_model.py
"""

from __future__ import annotations

from protocol import (ACT_BUY, ACT_NONE, ACT_SELL, MASK32, REJ_KILL, REJ_POS, REJ_RATE,
                      REJ_SIZE, Config, Output, Quote, config_errors, output_str,
                      quote_errors)


class GoldenModel:
    def __init__(self, cfg: Config | None = None):
        self.cfg: Config | None = None
        self.reset()
        if cfg is not None:
            self.configure(cfg)

    def reset(self) -> None:
        """Reset the three state variables (spec reset values). Config is untouched."""
        self.position = 0
        self.win_start = 0
        self.win_count = 0

    def configure(self, cfg: Config) -> None:
        errs = config_errors(cfg)
        if errs:
            raise ValueError(f"config violates range rules: {errs}")
        self.cfg = cfg

    def decide(self, q: Quote) -> Output:
        c = self.cfg
        if c is None:
            raise RuntimeError("configure() must be called before decide()")
        errs = quote_errors(q)
        if errs:
            raise ValueError(f"quote violates range rules: {errs}")

        # ---- strategy ----
        valid = (q.ask_px > q.bid_px) and (q.bid_sz + q.ask_sz > 0)
        spread_ok = valid and (q.ask_px - q.bid_px <= c.max_spread)
        # imb is signed (+-65535); tot is 0..131070.
        imb = q.bid_sz - q.ask_sz
        tot = q.bid_sz + q.ask_sz

        action, price, qty = ACT_NONE, 0, 0
        if spread_ok:
            if imb * 256 > c.thresh * tot:
                action, price = ACT_BUY, q.ask_px
            elif -imb * 256 > c.thresh * tot:
                action, price = ACT_SELL, q.bid_px
        if action != ACT_NONE:
            qty = c.order_qty

        # ---- rate window update: every quote, before the rate check ----
        if ((q.ts_us - self.win_start) & MASK32) >= c.rate_win_us:
            self.win_start = q.ts_us
            self.win_count = 0

        # ---- risk checks: only when the strategy wants to trade ----
        reject = 0
        if action != ACT_NONE:
            new_pos = self.position + qty if action == ACT_BUY else self.position - qty
            if c.enable == 0:
                reject |= REJ_KILL
            if qty > c.max_order_sz:
                reject |= REJ_SIZE
            if abs(new_pos) > c.max_pos:
                reject |= REJ_POS
            if self.win_count >= c.rate_max:
                reject |= REJ_RATE
            if reject == 0:
                self.position = new_pos
                self.win_count += 1

        return Output(action, reject, price, qty, self.position)


# ---------------------------------------------------------------- self test
def _self_test() -> int:
    """Hand-computed cases. Each comment shows the arithmetic."""
    N, B, S = ACT_NONE, ACT_BUY, ACT_SELL
    failures = 0

    def run(title, cfg, cases):
        nonlocal failures
        m = GoldenModel(cfg)
        print(f"-- {title}: {cfg}")
        for i, (quote, expected, why) in enumerate(cases):
            got = m.decide(Quote(*quote))
            ok = got == Output(*expected)
            failures += not ok
            print(f"  [{'ok' if ok else 'FAIL'}] {i:2d} {output_str(got):48s} {why}")
            if not ok:
                print(f"         expected {output_str(Output(*expected))}")

    # Config A: the spec 2.4 worked example's config.
    cfg_a = Config(thresh=77, max_spread=5, order_qty=10, max_order_sz=100,
                   max_pos=50, rate_max=3, rate_win_us=1000, enable=1)
    run("basic / edges / rate / position", cfg_a, [
        ((1000, 10000, 900, 10002, 100), (B, 0, 10002, 10, 10),
         "spec 2.4: 800*256=204800 > 77*1000; new window; pos 10"),
        ((1100, 10000, 100, 10002, 900), (S, 0, 10000, 10, 0),
         "SELL at bid; win_count 1->2"),
        ((1200, 10000, 500, 10002, 500), (N, 0, 0, 0, 0),
         "balanced, no trade"),
        ((1300, 10000, 333, 10001, 179), (N, 0, 0, 0, 0),
         "equality: 154*256 = 39424 = 77*512 -> no trade"),
        ((1400, 10000, 334, 10001, 179), (B, 0, 10001, 10, 10),
         "equality+1: 155*256=39680 > 77*513=39501; win_count 3"),
        ((1500, 10000, 900, 10002, 100), (B, REJ_RATE, 10002, 10, 10),
         "win_count 3 >= RATE_MAX 3 -> RATE"),
        ((2000, 10000, 900, 10002, 100), (B, 0, 10002, 10, 20),
         "2000-1000 >= 1000 -> new window, accepted"),
        ((2001, 10000, 900, 10006, 100), (N, 0, 0, 0, 20),
         "spread 6 > MAX_SPREAD 5"),
        ((2002, 10000, 900, 10005, 100), (B, 0, 10005, 10, 30),
         "spread 5 == MAX_SPREAD ok"),
        ((2003, 10000, 900, 10000, 100), (N, 0, 0, 0, 30),
         "locked book (ask == bid)"),
        ((2004, 10000, 0, 10002, 0), (N, 0, 0, 0, 30),
         "both sizes zero"),
        ((2005, 10000, 900, 10002, 100), (B, 0, 10002, 10, 40),
         "win_count 3"),
        ((3005, 10000, 900, 10002, 100), (B, 0, 10002, 10, 50),
         "new window; pos 50 == MAX_POS ok"),
        ((3006, 10000, 900, 10002, 100), (B, REJ_POS, 10002, 10, 50),
         "|60| > 50 -> POSITION"),
        ((3007, 10000, 0, 10002, 1000), (S, 0, 10000, 10, 40),
         "bid_sz 0: imb=-1000 -> SELL"),
    ])

    # Config B: every reject bit at once.
    cfg_b = Config(thresh=77, max_spread=5, order_qty=200, max_order_sz=100,
                   max_pos=50, rate_max=0, rate_win_us=1000, enable=0)
    run("all reject bits", cfg_b, [
        ((10, 10000, 900, 10002, 100), (B, REJ_KILL | REJ_SIZE | REJ_POS | REJ_RATE, 10002, 200, 0),
         "KILL, 200>100 SIZE, |200|>50 POS, 0>=0 RATE"),
        ((20, 10000, 500, 10002, 500), (N, 0, 0, 0, 0),
         "no order -> no reject bits even with ENABLE=0"),
    ])

    # Config C: rate window across the u32 wrap.
    cfg_c = Config(thresh=77, max_spread=5, order_qty=1, max_order_sz=100,
                   max_pos=1000, rate_max=2, rate_win_us=100, enable=1)
    run("timestamp wrap", cfg_c, [
        ((0xFFFFFFC0, 10000, 900, 10002, 100), (B, 0, 10002, 1, 1),
         "diff from win_start=0 is huge -> new window"),
        ((0xFFFFFFF0, 10000, 900, 10002, 100), (B, 0, 10002, 1, 2),
         "diff 48 < 100, win_count 2"),
        ((0x00000010, 10000, 900, 10002, 100), (B, REJ_RATE, 10002, 1, 2),
         "wrapped diff (0x10-0xFFFFFFC0) mod 2^32 = 80 < 100 -> RATE"),
        ((0x00000024, 10000, 900, 10002, 100), (B, 0, 10002, 1, 3),
         "wrapped diff = 100 >= 100 -> new window"),
    ])

    # SELLs driving the position negative.
    cfg_d = Config(thresh=77, max_spread=5, order_qty=30, max_order_sz=100,
                   max_pos=50, rate_max=100, rate_win_us=1000, enable=1)
    run("negative position", cfg_d, [
        ((5, 10000, 100, 10002, 900), (S, 0, 10000, 30, -30), "pos -30"),
        ((6, 10000, 100, 10002, 900), (S, REJ_POS, 10000, 30, -30), "|-60| > 50"),
        ((7, 10000, 900, 10002, 100), (B, 0, 10002, 30, 0), "back to 0"),
    ])

    print("PASS" if failures == 0 else f"FAIL: {failures} case(s)")
    return failures


if __name__ == "__main__":
    raise SystemExit(1 if _self_test() else 0)
