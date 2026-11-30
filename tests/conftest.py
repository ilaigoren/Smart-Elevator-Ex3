"""Shared fixtures."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.core.config import SimConfig  # noqa: E402
from src.core.models import CallRequest  # noqa: E402

PARAMS = {"speed": 1.0, "door_open": 2.0, "door_close": 2.0, "transfer": 1.0, "accel": 2.0}


@pytest.fixture
def params() -> dict:
    return dict(PARAMS)


@pytest.fixture
def cfg() -> SimConfig:
    """Small, fast building: floors 0..9, 3 cars, capacity 8, 10-minute horizon."""
    return SimConfig.from_dict({
        "building": {"min_floor": 0, "max_floor": 9, "num_elevators": 3, "lobby_floor": 0},
        "elevator": {"capacity": 8, "speed_floors_per_sec": 1.0, "door_open_time": 2.0,
                     "door_close_time": 2.0, "passenger_transfer_time": 1.0, "accel_decel_delay": 2.0},
        "simulation": {"duration_sec": 600, "time_step_sec": 0.05, "drain": True, "max_drain_sec": 3600,
                       "allocation_mode": "LOCAL", "algorithm": "DD", "random_seed": 7},
        "traffic": {"profile": "uniform", "arrival_rate_per_min": 6.0},
    })


@pytest.fixture
def repo_root() -> Path:
    return ROOT


def car(id=0, pos=0.0, dir=0, moving=False, busy=0.0, cap=8, riders=(), waiting=()) -> dict:
    """Build a wire-format elevator snapshot for unit tests."""
    return {"id": id, "pos": float(pos), "dir": dir, "moving": moving, "busy": busy, "cap": cap,
            "riders": list(riders), "waiting": [list(w) for w in waiting]}


def reqs(*rows) -> list[CallRequest]:
    return [CallRequest(i, float(t), s, d) for i, (t, s, d) in enumerate(rows)]
