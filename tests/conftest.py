"""Shared fixtures.

The ``cfg`` building is small and fully deterministic: floors 0..9, three
identical cars, ``acceleration = 1`` and ``vmax = 1`` (a trip of ``d >= 1``
floors takes exactly ``d + 1`` s), doors 2 s + 2 s, boarding exactly 1 s
(``std = 0``).
"""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.core.config import SimConfig, SimulationConfig  # noqa: E402
from src.core.models import CallRequest  # noqa: E402

EXAMPLE_CONFIG = ROOT / "data" / "example.config.json"
PHYS = {"vmax": 1.0, "acc": 1.0, "door_open": 2.0, "door_close": 2.0, "board": 1.0}


def elevator_json(eid: str, floors=None, initial_floor: int = 0, **over) -> dict:
    e = {"id": eid, "floors": floors if floors is not None else {"min": 0, "max": 9},
         "initial_floor": initial_floor, "max_weight_kg": 800, "max_persons": 8,
         "door_open_s": 2.0, "door_close_s": 2.0, "max_speed_floors_per_s": 1.0,
         "acceleration_floors_per_s2": 1.0, "boarding_time_s": {"mean": 1.0, "std": 0.0, "min": 1.0}}
    e.update(over)
    return e


def small_contract(n_cars: int = 3, seed: int = 7, **elevator_over) -> dict:
    return {"seed": seed, "building": {
        "name": "Test Building", "floors": {"min": 0, "max": 9},
        "metadata": {"building_type": "office", "lobby_floor": 0},
        "elevators": [elevator_json(f"E{i + 1}", **elevator_over) for i in range(n_cars)]}}


def example_contract() -> dict:
    return json.loads(EXAMPLE_CONFIG.read_text(encoding="utf-8"))


def make_cfg(contract: dict, **sections) -> SimConfig:
    base = dict(simulation={"duration_sec": 600}, traffic={"profile": "uniform", "arrival_rate_per_min": 6.0})
    for k, v in sections.items():
        base[k] = {**base.get(k, {}), **v}
    return SimConfig.from_dict(contract, **base)


@pytest.fixture
def contract() -> dict:
    return copy.deepcopy(small_contract())


@pytest.fixture
def cfg() -> SimConfig:
    return make_cfg(small_contract())


@pytest.fixture
def example() -> SimulationConfig:
    return SimulationConfig.load(EXAMPLE_CONFIG)


@pytest.fixture
def example_cfg() -> SimConfig:
    return make_cfg(example_contract())


@pytest.fixture
def params() -> dict:
    return dict(PHYS)


@pytest.fixture
def repo_root() -> Path:
    return ROOT


def car(id=0, pos=0.0, dir=0, moving=False, busy=0.0, cap=8, riders=(), waiting=(), v=0.0, phys=None) -> dict:
    """Build a wire-format elevator snapshot for unit tests."""
    return {"id": id, "pos": float(pos), "dir": dir, "moving": moving, "v": v, "busy": busy, "cap": cap,
            "riders": list(riders), "waiting": [list(w) for w in waiting], "phys": dict(phys or PHYS)}


def reqs(*rows) -> list[CallRequest]:
    return [CallRequest(f"R{i + 1}", float(t), s, d) for i, (t, s, d) in enumerate(rows)]
