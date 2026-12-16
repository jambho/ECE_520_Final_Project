"""Latency and correctness analysis.

    python analyze.py


Main result: processing time, how long the chip takes to decide once it has the data.
    PS: timer ticks around sw_decide(), minus the cost of reading the timer.
    PL: the core's own cycle counter x 10 ns (L1).
Also reported: data transfer (PL only: L2 minus the timer cost minus processing),
L2 = timer ticks around the whole call, L3 = round trip measured on the PC.
"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from gen_streams import STREAMS_DIR
from protocol import (ACT_BUY, ACT_NONE, ACT_SELL, MASK32, REJ_KILL, REJ_POS, REJ_RATE, REJ_SIZE,
                      REJECT_BITS, load_config_json)

RESULTS_DIR = Path(__file__).resolve().parent.parent / "results"
TIMER_HZ = 666_666_687 / 2      # COUNTS_PER_SECOND on the board
PL_CYCLE_NS = 10.0              # 100 MHz
CPU_CYCLE_NS = 1e9 / 666_666_687
MODES = ("ps", "pl")
DECISION = ("action", "reject", "price", "qty", "position")
RISK_STREAMS = {"s07_risk_size": REJ_SIZE, "s08_risk_position": REJ_POS,
                "s09_risk_rate": REJ_RATE, "s10_kill_switch": REJ_KILL}
MIN_SAMPLES, MIN_RUNS = 10_000, 3

COLOR = {"ps": "#257de0", "pl": "#f47230"}
INK, MUTED, GRID = "#191919", "#666666", "#e4e4e4"
plt.rcParams.update({"font.size": 10, "axes.edgecolor": GRID, "axes.labelcolor": MUTED,
                     "xtick.color": MUTED, "ytick.color": MUTED, "text.color": INK,
                     "axes.titlelocation": "left", "axes.spines.top": False,
                     "axes.spines.right": False, "axes.grid": True, "grid.color": GRID,
                     "axes.axisbelow": True, "legend.frameon": False, "savefig.dpi": 160})


# ---------------------------------------------------------------- correctness
def read_rows(path: Path) -> list[dict]:
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def risk_failures(rows: list[dict], cfg) -> tuple[int, int]:
    """Recompute every order and its reject bits from the inputs alone.

    Returns (violating orders, rows where the board disagrees).
    """
    pos = win_start = win_count = violating = bad = 0
    for r in rows:
        ts, bid, bsz, ask, asz = (int(r[k]) for k in
                                  ("ts_us", "bid_px", "bid_sz", "ask_px", "ask_sz"))
        action = ACT_NONE
        if ask > bid and bsz + asz > 0 and ask - bid <= cfg.max_spread:
            lhs, rhs = (bsz - asz) * 256, cfg.thresh * (bsz + asz)
            action = ACT_BUY if lhs > rhs else ACT_SELL if -lhs > rhs else ACT_NONE
        if (ts - win_start) & MASK32 >= cfg.rate_win_us:
            win_start, win_count = ts, 0
        reject = 0
        if action != ACT_NONE:
            new_pos = pos + (cfg.order_qty if action == ACT_BUY else -cfg.order_qty)
            reject |= REJ_KILL if not cfg.enable else 0
            reject |= REJ_SIZE if cfg.order_qty > cfg.max_order_sz else 0
            reject |= REJ_POS if abs(new_pos) > cfg.max_pos else 0
            reject |= REJ_RATE if win_count >= cfg.rate_max else 0
            if reject:
                violating += 1
            else:
                pos, win_count = new_pos, win_count + 1
        got = tuple(r[k] for k in ("action", "reject", "position"))
        bad += got != (str(action), str(reject), str(pos))
    return violating, bad


def check_correctness(results: Path) -> tuple[list[dict], list[str]]:
    table, problems = [], []
    streams = [p for p in sorted(STREAMS_DIR.glob("s*.csv")) if not p.name.startswith("s13")]
    for stream in streams:
        name = stream.stem
        cfg = load_config_json(stream.with_suffix(".json"))
        data = {}
        for m in MODES:
            path = results / f"{name}_{m}.csv"
            if not path.exists():
                problems.append(f"{path.name} is missing")
                continue
            rows = data[m] = read_rows(path)
            rec = {"stream": name, "mode": m.upper(), "quotes": len(rows),
                   "orders": sum(r["action"] not in ("", "0") for r in rows)}
            for bit, label in REJECT_BITS:
                rec[label.lower()] = sum(bool(int(r["reject"] or 0) & bit) for r in rows)
            rec["mismatches"] = sum(r["match"] != "1" for r in rows)
            rec["pl_cycles"] = " ".join(sorted({r["pl_cycles"] for r in rows})) if m == "pl" else ""
            table.append(rec)
            if rec["mismatches"]:
                problems.append(f"{path.name}: {rec['mismatches']} mismatches or missing replies")
            if m == "pl" and len({r["pl_cycles"] for r in rows}) != 1:
                problems.append(f"{path.name}: pl_cycles is not constant")
            if name in RISK_STREAMS:
                violating, bad = risk_failures(rows, cfg)
                if bad or not violating:
                    problems.append(f"{path.name}: risk check, {violating} violating orders, "
                                    f"{bad} rows disagree")
                if not any(int(r["reject"] or 0) & RISK_STREAMS[name] for r in rows):
                    problems.append(f"{path.name}: expected reject bit never appears")
            if name == "s09_risk_rate":
                rej = [int(r["reject"] or 0) for r in rows]
                first = next((i for i, x in enumerate(rej) if x & REJ_RATE), len(rej))
                if not any(r["action"] in ("1", "2") and x == 0
                           for r, x in zip(rows[first:], rej[first:])):
                    problems.append(f"{path.name}: no order accepted after a rate reject")
        if len(data) == 2:
            diff = sum(any(a[k] != b[k] for k in DECISION)
                       for a, b in zip(data["ps"], data["pl"]))
            if diff or len(data["ps"]) != len(data["pl"]):
                problems.append(f"{name}: PS and PL differ on {diff} quotes")
    return table, problems


# ---------------------------------------------------------------- latency
def load_runs(results: Path, stream: str) -> dict[str, dict[int, dict[str, np.ndarray]]]:
    runs = {m: {} for m in MODES}
    for m in MODES:
        for path in sorted(results.glob(f"{stream}_{m}_run*.csv")):
            rows = [r for r in read_rows(path) if r["rtt_ns"]]
            get = lambda k: np.array([int(r[k]) for r in rows], dtype=float)
            runs[m][int(path.stem.rsplit("run", 1)[1])] = {
                "seq": get("seq"), "l1": get("pl_cycles") * PL_CYCLE_NS,
                "l2": get("t_decision_ticks") / TIMER_HZ * 1e9,
                "board": get("t_board_ticks") / TIMER_HZ * 1e9, "l3": get("rtt_ns"),
                "bad": np.array([r["match"] != "1" for r in rows])}
    return runs


def add_processing(runs, overhead: float) -> None:
    """Split L2 into processing and data transfer, after removing the timer cost."""
    for m in MODES:
        for r in runs[m].values():
            net = r["l2"] - overhead
            r["proc"] = r["l1"] if m == "pl" else net
            r["transfer"] = net - r["proc"]


def stats(x: np.ndarray) -> dict[str, float]:
    return {"n": len(x), "min": x.min(), "median": np.median(x), "mean": x.mean(),
            "p99": np.percentile(x, 99), "max": x.max(), "std": x.std()}


def load_bench(path: Path) -> dict[str, tuple[float, float, float]]:
    out = {}
    if path.exists():
        for line in path.read_text().splitlines():
            f = line.split(",")
            if f[0] == "BENCH" and len(f) == 6:
                out[f[1]] = tuple(float(v) for v in f[3:])
    return out


# ---------------------------------------------------------------- plots
def save(fig, path: Path) -> None:
    fig.tight_layout()
    fig.savefig(path, facecolor="white")
    plt.close(fig)


def plot_hist(pool, path):
    hi = max(pool[m]["l2"].max() for m in MODES)
    bins = np.arange(0, hi + 30, 30)        # 30 ns = 10 timer ticks
    fig, ax = plt.subplots(figsize=(8, 4))
    for m in MODES:
        x = pool[m]["l2"]
        ax.hist(x, bins, weights=np.full(len(x), 100 / len(x)), color=COLOR[m], alpha=0.85,
                label=f"{m.upper()} (median {np.median(x):,.0f} ns)")
    ax.set(title="Whole call on the board, including data transfer (L2)", xlabel="Time (ns)", ylabel="Share of quotes (%)")
    ax.legend()
    save(fig, path)


def plot_processing(pool, path):
    fig, ax = plt.subplots(figsize=(8, 4))
    x = pool["ps"]["proc"]
    bins = np.arange(0, x.max() + 12, 12)    # 12 ns = 4 timer ticks
    ax.hist(x, bins, weights=np.full(len(x), 100 / len(x)), color=COLOR["ps"], alpha=0.85,
            label=f"PS (median {np.median(x):,.0f} ns)")
    v = np.median(pool["pl"]["proc"])
    ax.bar(v, 100, width=4, color=COLOR["pl"], label=f"PL (always {v:,.0f} ns)")
    ax.set(title="Time to decide once the data has arrived", xlabel="Time (ns)",
           ylabel="Share of quotes (%)", xlim=(0, None), ylim=(0, 105))
    ax.legend()
    save(fig, path)


def plot_cdf(pool, key, scale, title, unit, log, path):
    fig, ax = plt.subplots(figsize=(8, 4))
    for m in MODES:
        x = np.sort(pool[m][key]) / scale
        ax.plot(x, np.arange(1, len(x) + 1) / len(x) * 100, color=COLOR[m], lw=2, label=m.upper())
    if log:
        ax.set_xscale("log")
    ax.set(title=title, xlabel=f"Time ({unit}{', log scale' if log else ''})",
           ylabel="Quotes at or below (%)", ylim=(0, 101))
    ax.legend()
    save(fig, path)


def plot_series(runs, path):
    fig, axes = plt.subplots(2, 1, figsize=(8, 5.5), sharex=True)
    for ax, m in zip(axes, MODES):
        k = min(runs[m])
        r = runs[m][k]
        ax.plot(r["seq"], r["l2"], ".", ms=2, color=COLOR[m])
        ax.set(title=f"{m.upper()}, run {k}", ylabel="L2 (ns)")
    axes[1].set_xlabel("Quote number")
    fig.suptitle("Whole call for each quote, including data transfer (each panel has its own scale)", x=0.02, ha="left")
    save(fig, path)


def breakdown(pool, bench, overhead):
    """Median ns of each part. The PL transfer is split using the micro-benchmarks."""
    parts = {}
    for m in MODES:
        proc, transfer = np.median(pool[m]["proc"]), np.median(pool[m]["transfer"])
        p = {"PC + wire": np.median(pool[m]["l3"] - pool[m]["board"]),
             "Receive, send, timer": np.median(pool[m]["board"] - pool[m]["l2"]) + overhead}
        stages = ("pl_quote_writes", "pl_start_poll", "pl_result_reads")
        if m == "ps":
            p["PS decides"] = proc
        elif all(n in bench for n in stages):
            # The decision happens during the poll, so take it out of that stage.
            net = [bench[n][1] - overhead for n in stages]
            net[1] -= proc
            w, sp, rd = (transfer * x / sum(net) for x in net)
            p.update({"Write quote": w, "Start + wait": sp, "PL decides": proc, "Read result": rd})
        else:
            p.update({"Data transfer": transfer, "PL decides": proc})
        parts[m] = p
    return parts


def plot_breakdown(parts, path):
    palette = {"PC + wire": "#9c9c9c", "Receive, send, timer": "#c9c9c9", "PS decides": COLOR["ps"],
               "PL decides": COLOR["pl"], "Data transfer": "#00b894", "Write quote": "#00b894",
               "Start + wait": "#f2a600", "Read result": "#ee7fac"}
    fig, axes = plt.subplots(2, 1, figsize=(9, 5))
    for ax, scale, unit, skip, title in (
            (axes[0], 1e3, "µs", (), "Whole trip: almost all of it is the PC and the wire"),
            (axes[1], 1.0, "ns", ("PC + wire",), "Zoomed in: time on the board only")):
        longest = max(sum(v for k, v in p.items() if k not in skip) for p in parts.values())
        for y, m in enumerate(reversed(MODES)):
            left = 0.0
            for label, v in parts[m].items():
                if label in skip:
                    continue
                w = v / scale
                ax.barh(y, w, left=left, height=0.5, color=palette[label], edgecolor="white", lw=2)
                if v > 0.05 * longest:
                    ax.text(left + w / 2, y, f"{w:,.0f}", ha="center", va="center",
                            color=INK if label != "PS decides" else "white")
                left += w
        ax.set_yticks([0, 1], ["PL", "PS"])
        ax.grid(axis="y", visible=False)
        ax.set(title=title, xlabel=f"Median time ({unit})")
    labels = list(dict.fromkeys(k for p in parts.values() for k in p))
    fig.legend([plt.Rectangle((0, 0), 1, 1, color=palette[k]) for k in labels], labels,
               loc="lower center", ncol=4, fontsize=9)
    fig.tight_layout(rect=(0, 0.11, 1, 1))
    fig.savefig(path, facecolor="white")
    plt.close(fig)


# ---------------------------------------------------------------- CPU profile
def load_profile(path: Path) -> dict | None:
    """Per-call averages from profile.txt, with the measuring cost subtracted."""
    if not path.exists():
        return None
    count, stage = {}, {}
    for line in path.read_text().splitlines():
        f = line.split(",")
        if f[0] in ("COUNT", "STAGE"):
            n = int(f[2])
            v = np.array([int(x) for x in f[3:]], dtype=float) / max(n, 1)
            (count if f[0] == "COUNT" else stage)[f[1]] = (n, v)
    if "empty" not in count or "live_none" not in count:
        return None
    # Weight every kind of run by how often each action happened during trading.
    n = {a: count[f"live_{a}"][0] for a in ("none", "buy", "sell")}
    w = {a: n[a] / sum(n.values()) for a in n}
    avg = lambda tab, kind: sum(w[a] * (tab[f"{kind}_{a}"][1] - tab["empty"][1]) for a in w)
    out = {k: avg(count, k) for k in ("live", "sorted")}
    # Cold runs are only there to prove that the miss counters work, so nothing is subtracted.
    cold = [count[f"cold_{a}"] for a in w]
    out["cold"] = sum(n * v for n, v in cold) / sum(n for n, _ in cold)
    out["stage"] = avg(stage, "live")
    return out


def profile_parts(prof):
    live, easy = prof["live"][0] * CPU_CYCLE_NS, prof["sorted"][0] * CPU_CYCLE_NS
    cause = {"Running instructions": easy, "Wrong branch guesses": live - easy}
    st = prof["stage"] * CPU_CYCLE_NS
    step = {"Strategy": st[0], "Rate window": st[1], "Risk checks": st[2], "Save result": st[3],
            "Call, return, other": live - st.sum()}
    return live, cause, step


def plot_profile(prof, pl_ns, path):
    live, cause, step = profile_parts(prof)
    ps_colors = {"Running instructions": COLOR["ps"], "Wrong branch guesses": "#00b894",
                 "Strategy": "#257de0", "Rate window": "#f2a600", "Risk checks": "#ee7fac",
                 "Save result": "#008a17", "Call, return, other": "#c9c9c9"}
    fig, axes = plt.subplots(2, 1, figsize=(9, 6), sharex=True)
    for ax, parts, title in ((axes[0], cause, "Why the C function takes longer"),
                             (axes[1], step, "Which step of the C function takes the time")):
        for y, label, segs in ((1, "PS", parts), (0, "PL", {"PL decides": pl_ns})):
            left = 0.0
            for name, v in segs.items():
                c = COLOR["pl"] if name == "PL decides" else ps_colors[name]
                ax.barh(y, v, left=left, height=0.5, color=c, edgecolor="white", lw=2, label=name)
                if v > 8:
                    ax.text(left + v / 2, y, f"{v:,.0f}", ha="center", va="center",
                            color="white" if c == COLOR["ps"] else INK)
                left += v
        ax.set_yticks([0, 1], ["PL", "PS"])
        ax.grid(axis="y", visible=False)
        ax.set_title(title)
        ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.12 if ax is axes[0] else -0.22),
                  ncol=6, fontsize=8.5)
    axes[0].tick_params(labelbottom=False)
    axes[1].set_xlabel("Average time per decision (ns)")
    save(fig, path)


# ---------------------------------------------------------------- tables
def md_table(header: list[str], rows: list[list]) -> str:
    out = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    return "\n".join(out + ["| " + " | ".join(str(c) for c in r) + " |" for r in rows])


def write_csv(path: Path, rows: list[dict]) -> None:
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--results-dir", type=Path, default=RESULTS_DIR)
    ap.add_argument("--stream", default="s13_latency_run")
    a = ap.parse_args()
    out = a.results_dir

    # Correctness
    table, problems = check_correctness(out)
    if table:
        write_csv(out / "correctness_summary.csv", table)
    md = ["# Results summary", "", "Made by `host/analyze.py`.", "", "## Correctness", ""]
    md.append("All checks passed." if not problems else
              "**Problems:**\n\n" + "\n".join(f"- {p}" for p in problems))
    if table:
        md += ["", md_table(list(table[0]), [list(r.values()) for r in table])]

    # Latency
    runs = load_runs(out, a.stream)
    short = []
    for m in MODES:
        if len(runs[m]) < MIN_RUNS:
            short.append(f"{m.upper()}: {len(runs[m])} runs, need {MIN_RUNS}")
        for k, r in runs[m].items():
            if len(r["l2"]) < MIN_SAMPLES:
                short.append(f"{m.upper()} run {k}: {len(r['l2'])} samples, need {MIN_SAMPLES}")
            if r["bad"].any():
                short.append(f"{m.upper()} run {k}: {int(r['bad'].sum())} wrong decisions")
            if m == "pl" and len(set(r["l1"])) != 1:
                short.append(f"PL run {k}: pl_cycles is not constant")
    md += ["", "## Latency", ""]
    md.append(f"At least {MIN_RUNS} runs of {MIN_SAMPLES:,} quotes in each mode." if not short else
              "**Problems:**\n\n" + "\n".join(f"- {p}" for p in short))

    bench = load_bench(out / "microbench.txt")
    if "timer_overhead" not in bench:
        short.append("microbench.txt is missing (run run_microbench.py)")
    elif all(runs[m] for m in MODES):
        overhead = bench["timer_overhead"][1]
        add_processing(runs, overhead)
        pool = {m: {k: np.concatenate([r[k] for r in runs[m].values()])
                    for k in ("l1", "l2", "board", "l3", "proc", "transfer")} for m in MODES}
        levels = [("ps", "proc", "Processing (ns)", 1), ("pl", "proc", "Processing (ns)", 1),
                  ("pl", "transfer", "Data transfer (ns)", 1),
                  ("ps", "l2", "L2 whole call (ns)", 1), ("pl", "l2", "L2 whole call (ns)", 1),
                  ("ps", "l3", "L3 round trip (µs)", 1e3),
                  ("pl", "l3", "L3 round trip (µs)", 1e3)]
        recs = []
        for m, key, label, div in levels:
            groups = [("all", pool[m][key])] + [(k, r[key]) for k, r in sorted(runs[m].items())]
            for run, x in groups:
                recs.append({"mode": m.upper(), "metric": label, "run": run,
                             **{s: (v if s == "n" else round(v / div, 1))
                                for s, v in stats(x).items()}})
        write_csv(out / "latency_stats.csv", recs)
        cols = [c for c in recs[0] if c != "run"]
        total = [[f"{r[c]:,}" if not isinstance(r[c], str) else r[c] for c in cols]
                 for r in recs if r["run"] == "all"]
        ps, pl = (np.median(pool[m]["proc"]) for m in MODES)
        md += ["", "### Main result: processing time", "",
               "How long the chip takes to decide once it has the data.", "",
               md_table(cols, total[:2]), "",
               f"The PL is {ps / pl:.1f} times as fast as the PS (median {pl:,.0f} ns vs {ps:,.0f} ns).",
               "",
               f"- **PS:** timer around `sw_decide()`, minus {overhead:,.0f} ns for reading the timer.",
               "- **PL:** the core's own cycle counter x 10 ns.",
               "", "Median for each run (checks for drift):", "",
               md_table(["mode", "run", "median (ns)", "p99 (ns)", "std (ns)"],
                        [[r["mode"], r["run"], r["median"], r["p99"], r["std"]] for r in recs
                         if r["run"] != "all" and r["metric"].startswith("Proc")]),
               "", "### Also noted: data transfer and total time", "",
               "Data transfer is the time the processor spends sending the quote to the PL, "
               "waiting, and reading the result back. The PS has none: its data is already in "
               "its memory. L2 is the whole call, including transfer and the timer cost.", "",
               md_table(cols, total[2:]),
               "", "## Micro-benchmarks (ns)", "",
               "Times include the timer cost shown in the first row.", "",
               md_table(["benchmark", "min", "mean", "max"], [[n, *v] for n, v in bench.items()])]
        parts = breakdown(pool, bench, overhead)
        md += ["", "## Where the time goes (median ns)", "",
               "The PL transfer is split using the micro-benchmarks, scaled to its measured median.", "",
               md_table(["mode", "part", "ns"], [[m.upper(), k, f"{v:,.0f}"]
                                                for m in MODES for k, v in parts[m].items()])]
        prof = load_profile(out / "profile.txt")
        if prof is None:
            short.append("profile.txt is missing (run run_profile.py)")
        else:
            live, cause, step = profile_parts(prof)
            lv, so, co = prof["live"], prof["sorted"], prof["cold"]
            names = ["CPU cycles", "Instructions", "Wrong branch guesses", "Instruction cache misses",
                     "Data cache misses"]
            md += ["", "## Where the C function's time goes", "",
                   "From the CPU's own counters (average per decision, measuring cost removed). "
                   f"This method gives {live:,.0f} ns; the timer gives "
                   f"{pool['ps']['proc'].mean():,.0f} ns on average, so treat the split as approximate.",
                   "", md_table(["cause", "ns"], [[k, f"{v:,.0f}"] for k, v in cause.items()]),
                   "", md_table(["step", "ns"], [[k, f"{v:,.0f}"] for k, v in step.items()]),
                   "", md_table(["per decision", "during trading", "easy-to-guess order",
                                 "caches emptied (counter check)"],
                                [[n, f"{abs(round(lv[i], 2)):.2f}", f"{abs(round(so[i], 2)):.2f}", f"{co[i]:.2f}"]
                                 for i, n in enumerate(names)]),
                   "", "- Wrong branch guesses: time during trading minus the same quotes sorted by "
                   "action. An estimate, since sorting also changes some risk results.",
                   "- Steps: measured by a copy of the function with time stamps. "
                   "\"Call, return, other\" is what is left over."]
            plot_profile(prof, np.median(pool["pl"]["proc"]), out / "c_function_profile.png")
        plot_processing(pool, out / "processing_time.png")
        plot_hist(pool, out / "l2_histogram.png")
        plot_cdf(pool, "l2", 1, "Whole call on the board, including data transfer (L2)", "ns", False, out / "l2_cdf.png")
        plot_cdf(pool, "l3", 1e3, "Round trip measured on the PC (L3)", "µs", True,
                 out / "l3_cdf.png")
        plot_series(runs, out / "l2_timeseries.png")
        plot_breakdown(parts, out / "breakdown.png")

    (out / "summary.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    print("\n".join(md))
    ok = not problems and not short
    print(f"\n{'PASS' if ok else 'FAIL'} -> {out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
