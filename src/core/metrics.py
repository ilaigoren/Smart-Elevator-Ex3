"""Metrics collection and contract ``output.csv`` export (Section 12)."""
from __future__ import annotations

import json
import statistics
from pathlib import Path
from typing import Iterable, Optional

from .contract import output_csv, write_output_csv
from .models import AllocationResult, Passenger, StopEvent

def _pct(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    k = (len(s) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


class MetricsLogger:
    """Collects passenger lifecycles, stop events and allocation latencies."""

    def __init__(self) -> None:
        self.passengers: dict[str, Passenger] = {}
        self.stop_events: list[StopEvent] = []
        self.allocations: dict[str, AllocationResult] = {}

    # ------------------------------------------------------------ record
    def on_request(self, p: Passenger) -> None:
        self.passengers[p.rid] = p

    def on_allocation(self, rid: str, result: AllocationResult) -> None:
        self.allocations[rid] = result

    def on_stop_event(self, ev: StopEvent) -> None:
        self.stop_events.append(ev)

    # ------------------------------------------------------------ queries
    @property
    def completed(self) -> list[Passenger]:
        return [p for p in self.passengers.values() if p.dropoff_time is not None]

    def summary(self, elevators: Optional[Iterable] = None, algorithm: str = "", mode: str = "") -> dict:
        done = self.completed
        waits = [p.wait_time for p in done if p.wait_time is not None]
        totals = [p.total_time for p in done if p.total_time is not None]
        rides = [p.ride_time for p in done if p.ride_time is not None]
        lat = [a.latency_ms for a in self.allocations.values()]
        out = {
            "algorithm": algorithm,
            "allocation_mode": mode,
            "requests": len(self.passengers),
            "completed": len(done),
            "avg_wait": round(statistics.fmean(waits), 3) if waits else 0.0,
            "p95_wait": round(_pct(waits, 0.95), 3),
            "max_wait": round(max(waits), 3) if waits else 0.0,
            "avg_ride": round(statistics.fmean(rides), 3) if rides else 0.0,
            "avg_total": round(statistics.fmean(totals), 3) if totals else 0.0,
            "p95_total": round(_pct(totals, 0.95), 3),
            "sum_total": round(sum(totals), 3),
            "alloc_latency_avg_ms": round(statistics.fmean(lat), 3) if lat else 0.0,
            "alloc_latency_p95_ms": round(_pct(lat, 0.95), 3),
            "fallbacks": sum(1 for a in self.allocations.values() if a.source == "FALLBACK"),
        }
        if elevators is not None:
            elevators = list(elevators)
            out["total_stops"] = sum(e.stops_made for e in elevators)
            out["floors_travelled"] = round(sum(e.floors_travelled for e in elevators), 1)
            out["max_load_seen"] = max((e.max_load_seen for e in elevators), default=0)
        return out

    # ------------------------------------------------------------ export
    def output_rows(self) -> list[dict]:
        """Three rows per request - ASSIGN (request time, at ``src``), PICKUP
        (doors open at ``src``), DROPOFF (doors open at ``dst``) - for every
        request that has been assigned.  Requests still in progress only
        contribute the rows that already happened."""
        rows = []
        for p in self.passengers.values():
            if not p.elevator_name:
                continue
            r = p.request
            base = {"request_id": r.request_id, "src": r.src, "dst": r.dst, "elevator_id": p.elevator_name}
            rows.append(dict(base, time_s=r.time_s, event="ASSIGN", floor=r.src))
            if p.pickup_time is not None:
                rows.append(dict(base, time_s=p.pickup_time, event="PICKUP", floor=r.src))
            if p.dropoff_time is not None:
                rows.append(dict(base, time_s=p.dropoff_time, event="DROPOFF", floor=r.dst))
        return rows

    def output_csv(self) -> str:
        return output_csv(self.output_rows())

    def write_output(self, path: str | Path) -> Path:
        return write_output_csv(self.output_rows(), path)

    @staticmethod
    def write_summary(summary: dict, path: str | Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
        return path
