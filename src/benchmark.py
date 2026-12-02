"""Benchmark DD vs SCAN vs FCFS across traffic profiles + HIL latency.

    python -m src.benchmark                 # full run, writes docs/results/
    python -m src.benchmark --seeds 1 --quick
    python -m src.benchmark --config data/example.config.json

Any contract ``SimulationConfig`` works; each algorithm runs through the
contract interface (ElevatorState + Request -> Response).

Outputs (in ``docs/results/``):
    benchmark.csv        one row per (profile, algorithm, seed)
    benchmark_mean.csv   mean over seeds
    load_sweep.csv       up-peak, varying arrival rate
    hil_latency.json     allocation latency: in-process vs HTTP firmware emulator
    *.png                charts (if matplotlib is installed)
"""
from __future__ import annotations

import argparse
import csv
import json
import statistics
import sys
from pathlib import Path
from typing import Optional

from .core.config import ALGORITHMS, TRAFFIC_PROFILES, SimConfig
from .core.contract import safe_console
from .generator.request_generator import RequestGenerator
from .simulator.engine import Simulator, reference_bridge

OUT = Path("docs/results")
METRICS = ["requests", "completed", "avg_wait", "p95_wait", "max_wait", "avg_ride", "avg_total",
           "p95_total", "sum_total", "total_stops", "floors_travelled", "eta_mae"]
COLORS = {"DD": "#257de0", "SCAN": "#f47230", "FCFS": "#00b894"}   # validated categorical slots 1-3


def run_one(cfg: SimConfig, profile: str, algo: str, seed: int, rate: Optional[float] = None) -> dict:
    gen = RequestGenerator(cfg.contract, profile, seed=seed, rate_per_min=rate or cfg.rate,
                           duration_sec=cfg.simulation.duration_sec)
    reqs = gen.generate()
    c = cfg.with_overrides(simulation={"algorithm": algo, "allocation_mode": "LOCAL"})
    s = Simulator(c, reqs).run().summary
    row = {"profile": profile, "algorithm": algo, "seed": seed, "rate": gen.rate_per_min}
    row.update({k: s.get(k) for k in METRICS})
    return row


def mean_rows(rows: list[dict], keys=("profile", "algorithm", "rate")) -> list[dict]:
    groups: dict[tuple, list[dict]] = {}
    for r in rows:
        groups.setdefault(tuple(r[k] for k in keys), []).append(r)
    out = []
    for g, rs in groups.items():
        m = dict(zip(keys, g))
        for k in METRICS:
            vals = [r[k] for r in rs if r[k] is not None]
            m[k] = round(statistics.fmean(vals), 2) if vals else None
        m["seeds"] = len(rs)
        out.append(m)
    return out


def write_csv(rows: list[dict], path: Path) -> None:
    with path.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def hil_latency(cfg: SimConfig, n_requests_profile: str = "lunch") -> dict:
    """Run the same scenario with in-process DD and through the HTTP firmware emulator."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from tools.esp32_emulator import start_emulator

    reqs = RequestGenerator(cfg.contract, n_requests_profile, seed=1, rate_per_min=cfg.rate,
                            duration_sec=600).generate()
    out = {}
    srv, port = start_emulator()
    # same firmware, plus a 15 ms injected round trip to mimic a typical WiFi link
    srv_wifi, port_wifi = start_emulator(latency_ms=15.0)
    try:
        for label, sim_over, esp_over in (
            ("local_in_process", {"allocation_mode": "LOCAL"}, {}),
            ("esp32_http_emulator_localhost", {"allocation_mode": "ESP32"},
             {"host": "127.0.0.1", "port": port, "fallback_to_local": False}),
            ("esp32_http_emulator_15ms_link", {"allocation_mode": "ESP32"},
             {"host": "127.0.0.1", "port": port_wifi, "fallback_to_local": False}),
        ):
            c = cfg.with_overrides(simulation={"algorithm": "DD", **sim_over}, esp32=esp_over)
            # the in-process reference runs the same DD core on the same exact snapshots
            sim = Simulator(c, reqs, bridge=reference_bridge(c) if sim_over["allocation_mode"] == "LOCAL" else None)
            s = sim.run().summary
            lat = sorted(a.latency_ms for a in sim.metrics.allocations.values())
            out[label] = {"requests": len(lat), "avg_ms": round(statistics.fmean(lat), 3),
                          "p50_ms": round(lat[len(lat) // 2], 3), "p95_ms": s["alloc_latency_p95_ms"],
                          "max_ms": round(lat[-1], 3), "avg_total": s["avg_total"], "fallbacks": s["fallbacks"]}
    finally:
        srv.shutdown()
        srv_wifi.shutdown()
    return out


def charts(mean: list[dict], sweep: list[dict]) -> list[Path]:
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        print("matplotlib not installed - skipping charts")
        return []
    plt.rcParams.update({"font.size": 10, "axes.spines.top": False, "axes.spines.right": False,
                         "axes.edgecolor": "#9c9c9c", "axes.labelcolor": "#333333",
                         "xtick.color": "#555555", "ytick.color": "#555555"})
    paths = []
    profiles = [p for p in TRAFFIC_PROFILES if any(r["profile"] == p for r in mean)]

    def bars(metric: str, title: str, fname: str, cap: Optional[float] = None):
        fig, ax = plt.subplots(figsize=(8.5, 4.2), dpi=130)
        w = 0.26
        for i, algo in enumerate(ALGORITHMS):
            vals = [next(r[metric] for r in mean if r["profile"] == p and r["algorithm"] == algo) for p in profiles]
            xs = [j + (i - 1) * (w + 0.02) for j in range(len(profiles))]
            shown = [min(v, cap) if cap else v for v in vals]
            ax.bar(xs, shown, width=w, color=COLORS[algo], label=algo, edgecolor="white", linewidth=1)
            for x, v, s in zip(xs, vals, shown):
                txt = f"{v:.0f}" + ("▲" if cap and v > cap else "")
                ax.text(x, s + (cap or max(shown)) * 0.01, txt, ha="center", va="bottom", fontsize=8, color="#333")
        ax.set_xticks(range(len(profiles)), [p.replace("_", "-") for p in profiles])
        ax.set_ylabel("seconds")
        ax.set_title(title, loc="left", fontsize=11, color="#222")
        ax.grid(axis="y", color="#e6e6e6", linewidth=0.8)
        ax.set_axisbelow(True)
        fig.legend(*ax.get_legend_handles_labels(), frameon=False, ncol=3, loc="upper right",
                   bbox_to_anchor=(0.99, 0.995))
        if cap:
            ax.set_ylim(0, cap * 1.12)
            ax.text(1.0, -0.14, f"▲ bar clipped at {cap:.0f} s; label shows true value",
                    transform=ax.transAxes, ha="right", fontsize=8, color="#666")
        fig.tight_layout(rect=(0, 0, 1, 0.94))
        p = OUT / fname
        fig.savefig(p)
        plt.close(fig)
        paths.append(p)

    bars("avg_total", "Average total time (call → arrival), lower is better", "avg_total_by_profile.png", cap=120)
    bars("avg_wait", "Average waiting time (call → pickup), lower is better", "avg_wait_by_profile.png", cap=120)

    if sweep:
        fig, ax = plt.subplots(figsize=(8.5, 4.2), dpi=130)
        for algo in ALGORITHMS:
            pts = sorted((r["rate"], r["avg_total"]) for r in sweep if r["algorithm"] == algo)
            xs, ys = zip(*pts)
            ax.plot(xs, ys, color=COLORS[algo], linewidth=2, marker="o", markersize=5, label=algo)
            ax.annotate(algo, (xs[-1], ys[-1]), xytext=(6, 0), textcoords="offset points",
                        va="center", fontsize=9, color="#333")
        ax.set_yscale("log")
        ax.set_xlabel("arrivals per minute (up-peak)")
        ax.set_ylabel("average total time, s (log scale)")
        ax.set_title("Load sweep: how each algorithm degrades as traffic grows", loc="left", fontsize=11, color="#222")
        ax.grid(color="#e6e6e6", linewidth=0.8)
        ax.legend(frameon=False)
        fig.tight_layout()
        p = OUT / "load_sweep_up_peak.png"
        fig.savefig(p)
        plt.close(fig)
        paths.append(p)
    return paths


def main(argv: Optional[list[str]] = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="data/sim_config.json")
    ap.add_argument("--seeds", type=int, default=3)
    ap.add_argument("--quick", action="store_true", help="skip load sweep and HIL")
    ap.add_argument("--duration", type=float, default=1800.0, help="arrival window per run (s)")
    a = ap.parse_args(argv)
    safe_console()
    cfg = SimConfig.load(a.config, simulation={"duration_sec": a.duration})
    OUT.mkdir(parents=True, exist_ok=True)
    seeds = list(range(1, a.seeds + 1))

    rows = [run_one(cfg, p, algo, s) for p in TRAFFIC_PROFILES for algo in ALGORITHMS for s in seeds]
    write_csv(rows, OUT / "benchmark.csv")
    mean = mean_rows(rows)
    write_csv(mean, OUT / "benchmark_mean.csv")

    sweep: list[dict] = []
    if not a.quick:
        for rate in (4, 6, 8, 10, 12, 16, 20):
            for algo in ALGORITHMS:
                sweep += [run_one(cfg, "up_peak", algo, s, rate) for s in seeds]
        sweep = mean_rows(sweep)
        write_csv(sweep, OUT / "load_sweep.csv")
        hil = hil_latency(cfg)
        (OUT / "hil_latency.json").write_text(json.dumps(hil, indent=2))
        print(json.dumps(hil, indent=2))

    for p in charts(mean, sweep):
        print("chart ->", p)
    print(f"\n{'profile':10s} {'algo':5s} {'avg_wait':>9s} {'p95_wait':>9s} {'avg_ride':>9s} "
          f"{'avg_total':>10s} {'stops':>7s} {'floors':>8s}")
    for r in mean:
        print(f"{r['profile']:10s} {r['algorithm']:5s} {r['avg_wait']:9.1f} {r['p95_wait']:9.1f} "
              f"{r['avg_ride']:9.1f} {r['avg_total']:10.1f} {r['total_stops']:7.0f} {r['floors_travelled']:8.0f}")


if __name__ == "__main__":
    main()
