"""Simulator command line.

Contract usage (any contract config + any contract requests.csv)::

    python -m src.main --config data/example.config.json --requests requests.csv \\
        --algorithm dd --output output.csv

    # any JSON Lines allocator, e.g. our standalone one or another team's:
    python -m src.main --config cfg.json --requests requests.csv --algorithm external \\
        --allocator-cmd "python -m src.algorithm --algorithm scan" --output output.csv

Extras::

    python -m src.main --config data/sim_config.json --profile lunch    # generate traffic first
    python -m src.main --config data/sim_config.json --compare           # DD vs SCAN vs FCFS
    python -m src.main ... --algorithm dd --mode ESP32 --esp32-host 192.168.1.50   # hardware in the loop
"""
from __future__ import annotations

import argparse
import sys
from typing import Optional

from .core.config import TRAFFIC_PROFILES, TRANSPORTS, SimConfig
from .core.contract import ContractError, safe_console
from .core.esp32_bridge import BridgeError
from .generator.request_generator import RequestGenerator, read_requests, write_requests
from .simulator.engine import Simulator, compare_algorithms

KEYS = ["algorithm", "requests", "completed", "avg_wait", "p95_wait", "avg_ride", "avg_total",
        "total_stops", "floors_travelled", "eta_mae", "alloc_latency_avg_ms", "fallbacks"]
ALGORITHM_CHOICES = ("dd", "scan", "fcfs", "external")
DEFAULT_EXTERNAL = "python -m src.algorithm --algorithm dd"


def _config(a: argparse.Namespace) -> SimConfig:
    sim: dict = {"duration_sec": a.duration if a.duration else (None if a.requests else 1800.0)}
    algo = (a.algorithm or "dd").lower()
    if algo == "external":
        sim.update(allocation_mode="EXTERNAL", algorithm="DD", allocator_cmd=a.allocator_cmd or DEFAULT_EXTERNAL)
    else:
        sim.update(algorithm=algo.upper(), allocation_mode=a.mode or "LOCAL")
    if a.dt:
        sim["time_step_sec"] = a.dt
    traffic = {k: v for k, v in (("profile", a.profile), ("arrival_rate_per_min", a.rate)) if v}
    esp = {k: v for k, v in (("host", a.esp32_host), ("port", a.esp32_port), ("transport", a.transport)) if v}
    out = {k: v for k, v in (("output_csv", a.output), ("summary_json", a.summary)) if v}
    over = dict(simulation=sim, traffic=traffic, esp32=esp, output=out)
    if a.seed is not None:
        over["seed"] = a.seed
    return SimConfig.load(a.config, **over)


def _requests(cfg: SimConfig, a: argparse.Namespace):
    if a.requests:
        return read_requests(a.requests, cfg.contract)
    reqs = RequestGenerator(cfg.contract, cfg.profile, rate_per_min=cfg.rate,
                            duration_sec=cfg.simulation.duration_sec).generate()
    path = write_requests(reqs, cfg.output.requests_csv)
    print(f"generated {len(reqs)} requests ({cfg.profile}) -> {path.as_posix()}")
    return reqs


def _print_table(rows: list[dict]) -> None:
    keys = [k for k in KEYS if any(k in r for r in rows)]
    widths = {k: max(len(k), *(len(str(r.get(k, ""))) for r in rows)) for k in keys}
    print("  ".join(k.ljust(widths[k]) for k in keys))
    for r in rows:
        print("  ".join(str(r.get(k, "")).ljust(widths[k]) for k in keys))


def run(a: argparse.Namespace) -> None:
    cfg = _config(a)
    reqs = _requests(cfg, a)
    sim = Simulator(cfg, reqs)
    try:
        res = sim.run()
    finally:
        sim.close()
    paths = res.write_outputs(cfg.output)
    _print_table([res.summary])
    print()
    for label, path in paths.items():
        print(f"{label:8s} -> {path.as_posix()}")


def compare(a: argparse.Namespace) -> None:
    cfg = _config(a)
    reqs = _requests(cfg, a)
    cmp = compare_algorithms(cfg, reqs)
    print(f"{cfg.building.name}: {len(reqs)} requests, {cfg.building.num_elevators} cars\n")
    _print_table(cmp["results"])
    print()
    for base, imp in cmp["dd_improvement_pct"].items():
        print(f"DD vs {base:4s} (change, negative = DD better): " + "  ".join(
            f"{k} {-v:+.1f}%" if v is not None else f"{k} n/a" for k, v in imp.items()))


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m src.main", description="Smart elevator simulator (CONTRACT.md)")
    ap.add_argument("--config", default="data/sim_config.json", help="contract SimulationConfig JSON")
    ap.add_argument("--requests", help="contract requests.csv (default: generate from the config)")
    ap.add_argument("--algorithm", type=str.lower, choices=ALGORITHM_CHOICES, default="dd")
    ap.add_argument("--allocator-cmd", help=f"JSON Lines allocator for --algorithm external "
                                            f"(default: '{DEFAULT_EXTERNAL}')")
    ap.add_argument("--output", help="contract output.csv (default data/output.csv)")
    ap.add_argument("--summary", help="KPI summary JSON (default data/output_summary.json)")
    ap.add_argument("--compare", action="store_true", help="run DD, SCAN and FCFS on the same requests")
    ap.add_argument("--profile", choices=TRAFFIC_PROFILES, help="traffic profile when generating")
    ap.add_argument("--rate", type=float, help="arrivals per minute when generating")
    ap.add_argument("--duration", type=float, help="arrival window (s) when generating")
    ap.add_argument("--seed", type=int, help="override the config seed")
    ap.add_argument("--dt", type=float, help="simulation tick in seconds (default 0.05)")
    ap.add_argument("--mode", choices=("LOCAL", "ESP32"), help="ESP32 = Destination Dispatch firmware (HIL)")
    ap.add_argument("--transport", choices=TRANSPORTS)
    ap.add_argument("--esp32-host")
    ap.add_argument("--esp32-port", type=int)
    return ap


def main(argv: Optional[list[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in ("run", "compare"):          # legacy sub-commands
        if argv.pop(0) == "compare":
            argv.append("--compare")
    a = build_parser().parse_args(argv)
    safe_console()
    try:
        (compare if a.compare else run)(a)
    except (ContractError, BridgeError, ValueError) as exc:
        print(f"simulator: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
