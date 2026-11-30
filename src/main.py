"""Command-line entry point.

Examples::

    python -m src.main run                                   # config defaults
    python -m src.main run --algorithm SCAN --profile lunch
    python -m src.main run --requests data/requests.csv --mode ESP32 --esp32-host 192.168.1.50
    python -m src.main compare --profile up_peak             # DD vs SCAN vs FCFS
"""
from __future__ import annotations

import argparse
from typing import Optional

from .core.config import ALGORITHMS, ALLOCATION_MODES, TRAFFIC_PROFILES, SimConfig
from .generator.request_generator import RequestGenerator, read_requests, write_requests
from .simulator.engine import Simulator

KEYS = ["algorithm", "requests", "completed", "avg_wait", "p95_wait", "avg_ride", "avg_total",
        "total_stops", "floors_travelled", "eta_mae", "alloc_latency_avg_ms", "fallbacks"]


def _config(a: argparse.Namespace) -> SimConfig:
    cfg = SimConfig.load(a.config)
    sim, traffic, esp = {}, {}, {}
    if getattr(a, "algorithm", None):
        sim["algorithm"] = a.algorithm
    if getattr(a, "mode", None):
        sim["allocation_mode"] = a.mode
    if a.duration:
        sim["duration_sec"] = a.duration
    if a.seed is not None:
        sim["random_seed"] = a.seed
    if a.profile:
        traffic["profile"] = a.profile
    if a.rate:
        traffic["arrival_rate_per_min"] = a.rate
    if getattr(a, "esp32_host", None):
        esp["host"] = a.esp32_host
    if getattr(a, "esp32_port", None):
        esp["port"] = a.esp32_port
    if getattr(a, "transport", None):
        esp["transport"] = a.transport
    return cfg.with_overrides(simulation=sim, traffic=traffic, esp32=esp)


def _requests(cfg: SimConfig, path: Optional[str]):
    if path:
        return read_requests(path)
    reqs = RequestGenerator(cfg).generate()
    write_requests(reqs, cfg.output.requests_csv)
    return reqs


def _print_table(rows: list[dict]) -> None:
    keys = [k for k in KEYS if any(k in r for r in rows)]
    widths = {k: max(len(k), *(len(str(r.get(k, ""))) for r in rows)) for k in keys}
    print("  ".join(k.ljust(widths[k]) for k in keys))
    for r in rows:
        print("  ".join(str(r.get(k, "")).ljust(widths[k]) for k in keys))


def cmd_run(a: argparse.Namespace) -> None:
    cfg = _config(a)
    reqs = _requests(cfg, a.requests)
    sim = Simulator(cfg, reqs)
    try:
        res = sim.run()
    finally:
        sim.bridge.close()
    m, o = res.metrics, cfg.output
    m.write_stop_log(o.stop_log_csv)
    m.write_assignments(o.assignments_csv)
    m.write_summary(res.summary, o.summary_json)
    _print_table([res.summary])
    print(f"\nstop log      -> {o.stop_log_csv}\nassignments   -> {o.assignments_csv}\nsummary       -> {o.summary_json}")


def cmd_compare(a: argparse.Namespace) -> None:
    cfg = _config(a)
    reqs = _requests(cfg, a.requests)
    rows = []
    for algo in ALGORITHMS:
        c = cfg.with_overrides(simulation={"algorithm": algo, "allocation_mode": "LOCAL"})
        rows.append(Simulator(c, reqs).run().summary)
    print(f"profile={cfg.traffic.profile} rate={cfg.traffic.arrival_rate_per_min}/min "
          f"requests={len(reqs)} cars={cfg.building.num_elevators}\n")
    _print_table(rows)


def main(argv: Optional[list[str]] = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m src.main", description="Smart elevator destination dispatch")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, fn in (("run", cmd_run), ("compare", cmd_compare)):
        p = sub.add_parser(name)
        p.set_defaults(fn=fn)
        p.add_argument("--config", default="data/sim_config.json")
        p.add_argument("--requests", help="CSV/JSON request file (default: generate from config)")
        p.add_argument("--profile", choices=TRAFFIC_PROFILES)
        p.add_argument("--rate", type=float, help="arrivals per minute")
        p.add_argument("--duration", type=float)
        p.add_argument("--seed", type=int)
        if name == "run":
            p.add_argument("--algorithm", choices=ALGORITHMS)
            p.add_argument("--mode", choices=ALLOCATION_MODES)
            p.add_argument("--transport", choices=("HTTP", "BLE"))
            p.add_argument("--esp32-host")
            p.add_argument("--esp32-port", type=int)
    a = ap.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
