"""Typed, validated simulation configuration loaded from ``sim_config.json``.

Every section of the JSON file maps to one frozen dataclass so the rest of the
code base never touches raw dictionaries.  Validation happens once, at load
time, and raises :class:`ConfigError` with a precise message.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Mapping

ALGORITHMS = ("DD", "SCAN", "FCFS")
ALLOCATION_MODES = ("LOCAL", "ESP32")
TRAFFIC_PROFILES = ("uniform", "up_peak", "down_peak", "lunch")
TRANSPORTS = ("HTTP", "BLE")


class ConfigError(ValueError):
    """Raised when the configuration file is missing fields or is inconsistent."""


@dataclass(frozen=True)
class BuildingSpec:
    min_floor: int = 0
    max_floor: int = 19
    num_elevators: int = 4
    lobby_floor: int = 0

    @property
    def num_floors(self) -> int:
        return self.max_floor - self.min_floor + 1


@dataclass(frozen=True)
class ElevatorSpec:
    capacity: int = 12
    speed_floors_per_sec: float = 1.0
    door_open_time: float = 2.0
    door_close_time: float = 2.0
    passenger_transfer_time: float = 1.0
    accel_decel_delay: float = 2.0

    def to_params(self) -> dict[str, float]:
        """Physics parameters in the compact form used by ``dd_core`` and the ESP32."""
        return {
            "speed": self.speed_floors_per_sec,
            "door_open": self.door_open_time,
            "door_close": self.door_close_time,
            "transfer": self.passenger_transfer_time,
            "accel": self.accel_decel_delay,
        }


@dataclass(frozen=True)
class SimulationSpec:
    duration_sec: float = 1800.0
    time_step_sec: float = 0.05
    drain: bool = True
    max_drain_sec: float = 3600.0
    allocation_mode: str = "LOCAL"
    algorithm: str = "DD"
    random_seed: int = 42


@dataclass(frozen=True)
class TrafficSpec:
    profile: str = "up_peak"
    arrival_rate_per_min: float = 12.0
    lunch_lobby_share: float = 0.5


@dataclass(frozen=True)
class Esp32Spec:
    transport: str = "HTTP"
    host: str = "192.168.4.1"
    port: int = 80
    timeout_sec: float = 1.5
    fallback_to_local: bool = True
    ble_device_name: str = "ESP32-DD-Allocator"


@dataclass(frozen=True)
class OutputSpec:
    requests_csv: str = "data/requests.csv"
    stop_log_csv: str = "data/output_log.csv"
    assignments_csv: str = "data/output_requests.csv"
    summary_json: str = "data/output_summary.json"
    unified_csv: str = "data/unified_simulation_output.csv"


@dataclass(frozen=True)
class SimConfig:
    building: BuildingSpec = field(default_factory=BuildingSpec)
    elevator: ElevatorSpec = field(default_factory=ElevatorSpec)
    simulation: SimulationSpec = field(default_factory=SimulationSpec)
    traffic: TrafficSpec = field(default_factory=TrafficSpec)
    esp32: Esp32Spec = field(default_factory=Esp32Spec)
    output: OutputSpec = field(default_factory=OutputSpec)

    # ------------------------------------------------------------------ io
    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SimConfig":
        def section(name: str, klass: type) -> Any:
            raw = data.get(name, {}) or {}
            if not isinstance(raw, Mapping):
                raise ConfigError(f"section '{name}' must be an object")
            known = set(klass.__dataclass_fields__)
            unknown = set(raw) - known
            if unknown:
                raise ConfigError(f"unknown key(s) in '{name}': {sorted(unknown)}")
            return klass(**raw)

        try:
            cfg = cls(
                building=section("building", BuildingSpec),
                elevator=section("elevator", ElevatorSpec),
                simulation=section("simulation", SimulationSpec),
                traffic=section("traffic", TrafficSpec),
                esp32=section("esp32", Esp32Spec),
                output=section("output", OutputSpec),
            )
        except TypeError as exc:  # wrong value types for dataclass init
            raise ConfigError(str(exc)) from exc
        cfg.validate()
        return cfg

    @classmethod
    def load(cls, path: str | Path) -> "SimConfig":
        path = Path(path)
        if not path.exists():
            raise ConfigError(f"config file not found: {path}")
        with path.open(encoding="utf-8") as fh:
            return cls.from_dict(json.load(fh))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def with_overrides(self, **sections: Mapping[str, Any]) -> "SimConfig":
        """Return a copy with selected fields replaced, e.g. ``simulation={'algorithm': 'FCFS'}``."""
        updated = {name: replace(getattr(self, name), **vals) for name, vals in sections.items()}
        cfg = replace(self, **updated)
        cfg.validate()
        return cfg

    # ------------------------------------------------------------ validate
    def validate(self) -> None:
        b, e, s, t, h = self.building, self.elevator, self.simulation, self.traffic, self.esp32
        if b.max_floor <= b.min_floor:
            raise ConfigError("building.max_floor must be greater than building.min_floor")
        if not (b.min_floor <= b.lobby_floor <= b.max_floor):
            raise ConfigError("building.lobby_floor must lie within [min_floor, max_floor]")
        if b.num_elevators < 1:
            raise ConfigError("building.num_elevators must be >= 1")
        if e.capacity < 1:
            raise ConfigError("elevator.capacity must be >= 1")
        if e.speed_floors_per_sec <= 0:
            raise ConfigError("elevator.speed_floors_per_sec must be > 0")
        for name in ("door_open_time", "door_close_time", "passenger_transfer_time", "accel_decel_delay"):
            if getattr(e, name) < 0:
                raise ConfigError(f"elevator.{name} must be >= 0")
        if s.duration_sec <= 0:
            raise ConfigError("simulation.duration_sec must be > 0")
        if not (0 < s.time_step_sec <= 1.0):
            raise ConfigError("simulation.time_step_sec must be in (0, 1]")
        if s.algorithm not in ALGORITHMS:
            raise ConfigError(f"simulation.algorithm must be one of {ALGORITHMS}")
        if s.allocation_mode not in ALLOCATION_MODES:
            raise ConfigError(f"simulation.allocation_mode must be one of {ALLOCATION_MODES}")
        if t.profile not in TRAFFIC_PROFILES:
            raise ConfigError(f"traffic.profile must be one of {TRAFFIC_PROFILES}")
        if t.arrival_rate_per_min <= 0:
            raise ConfigError("traffic.arrival_rate_per_min must be > 0")
        if not (0.0 <= t.lunch_lobby_share <= 1.0):
            raise ConfigError("traffic.lunch_lobby_share must be in [0, 1]")
        if h.transport not in TRANSPORTS:
            raise ConfigError(f"esp32.transport must be one of {TRANSPORTS}")
        if h.timeout_sec <= 0:
            raise ConfigError("esp32.timeout_sec must be > 0")
