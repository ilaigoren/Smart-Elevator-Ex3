"""Metrics collection and CSV/JSON export."""
from __future__ import annotations

import csv
import io
import json
import statistics
from pathlib import Path
from typing import IO, Iterable, Optional

from .models import AllocationResult, Passenger, StopEvent

STOP_LOG_FIELDS = ["timestamp", "elevator_id", "floor", "action", "request_id", "wait_time", "total_time"]
ASSIGNMENT_FIELDS = ["request_id", "time", "src", "target", "elevator_id", "pickup_time",
                     "dropoff_time", "wait_time", "total_time", "predicted_arrival", "alloc_source",
                     "alloc_latency_ms"]
#: Requirement #10 - one file holding the input request list (time, src, target)
#: enriched with the allocated car, interleaved chronologically with every stop.
UNIFIED_FIELDS = ["event_type", "time", "src", "target", "elevator_id", "timestamp", "floor", "action",
                  "request_id", "wait_time", "total_time"]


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
        self.passengers: dict[int, Passenger] = {}
        self.stop_events: list[StopEvent] = []
        self.allocations: dict[int, AllocationResult] = {}

    # ------------------------------------------------------------ record
    def on_request(self, p: Passenger) -> None:
        self.passengers[p.rid] = p

    def on_allocation(self, rid: int, result: AllocationResult) -> None:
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
    def write_stop_log(self, path: str | Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        events = self._sorted_stops()
        with path.open("w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(STOP_LOG_FIELDS)
            for e in events:
                w.writerow([f"{e.timestamp:.3f}", e.elevator_id, e.floor, e.action.value, e.request_id,
                            f"{e.wait_time:.3f}", "" if e.total_time is None else f"{e.total_time:.3f}"])
        return path

    def write_assignments(self, path: str | Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)

        def fmt(x: Optional[float]) -> str:
            return "" if x is None else f"{x:.3f}"

        with path.open("w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(ASSIGNMENT_FIELDS)
            for p in sorted(self.passengers.values(), key=lambda p: (p.request.time, p.rid)):
                a = self.allocations.get(p.rid)
                w.writerow([p.rid, fmt(p.request.time), p.request.src, p.request.target, p.elevator_id,
                            fmt(p.pickup_time), fmt(p.dropoff_time), fmt(p.wait_time), fmt(p.total_time),
                            fmt(p.predicted_arrival), a.source if a else "", fmt(a.latency_ms) if a else ""])
        return path

    def _sorted_stops(self) -> list[StopEvent]:
        return sorted(self.stop_events, key=lambda e: (e.timestamp, e.elevator_id, e.action.value != "DROPOFF"))

    def unified_rows(self) -> list[list]:
        """Rows of the unified output, ordered by ``timestamp``.

        * ``REQUEST`` rows carry ``time, src, target`` exactly as in the input
          request list plus the allocated ``elevator_id`` (``timestamp`` = ``time``).
        * ``STOP`` rows carry ``timestamp, elevator_id, floor, action`` and the
          request they served; ``time/src/target`` are left empty.

        Filtering ``event_type == REQUEST`` and keeping ``time,src,target``
        reproduces the input file.  At equal timestamps a REQUEST precedes STOPs.
        """
        def fmt(x: Optional[float]) -> str:
            return "" if x is None else f"{x:.3f}"

        keyed: list[tuple[tuple, list]] = []
        for p in self.passengers.values():
            r = p.request
            keyed.append(((r.time, 0, r.request_id, 0),
                          ["REQUEST", fmt(r.time), r.src, r.target, p.elevator_id, fmt(r.time), "", "",
                           r.request_id, "", ""]))
        for i, e in enumerate(self._sorted_stops()):
            keyed.append(((e.timestamp, 1, i, 0),
                          ["STOP", "", "", "", e.elevator_id, fmt(e.timestamp), e.floor, e.action.value,
                           e.request_id, fmt(e.wait_time), fmt(e.total_time)]))
        keyed.sort(key=lambda kv: kv[0])
        return [row for _, row in keyed]

    def write_unified_to(self, fh: IO[str]) -> None:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(UNIFIED_FIELDS)
        w.writerows(self.unified_rows())

    def unified_csv(self) -> str:
        buf = io.StringIO()
        self.write_unified_to(buf)
        return buf.getvalue()

    def write_unified(self, path: str | Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", newline="", encoding="utf-8") as fh:
            self.write_unified_to(fh)
        return path

    @staticmethod
    def write_summary(summary: dict, path: str | Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
        return path
