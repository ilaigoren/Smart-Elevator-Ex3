"""Configuration.

Two layers, deliberately separate:

1. :class:`SimulationConfig` - the **shared class contract** (``CONTRACT.md``
   Sections 3-7).  Loaded from any contract JSON file, validated against
   ``docs/elevator-contract.schema.json`` (``additionalProperties: false``
   everywhere) and against the eight semantic rules of Section 13.  This is
   the only thing the generator, the algorithm and the simulator exchange.
2. :class:`SimConfig` - this project's *runtime* knobs (time step, traffic
   profile, ESP32 link, output paths).  They are not part of the contract,
   so they never appear in the JSON file; they come from code defaults and
   command-line flags.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

from .contract import ContractError, schema_errors, validate

ALGORITHMS = ("DD", "SCAN", "FCFS")
#: LOCAL    - algorithm in-process, spoken to through contract messages
#: EXTERNAL - algorithm in a subprocess, JSONL contract messages on stdin/stdout
#: ESP32    - Destination Dispatch firmware over HTTP/BLE (hardware in the loop)
ALLOCATION_MODES = ("LOCAL", "EXTERNAL", "ESP32")
TRAFFIC_PROFILES = ("uniform", "up_peak", "down_peak", "lunch")
TRANSPORTS = ("HTTP", "BLE")
BUILDING_TYPES = ("office", "residential", "hotel", "hospital", "mixed")
#: traffic pattern hinted by ``building.metadata.building_type``
PROFILE_FOR_BUILDING = {"office": "up_peak", "residential": "down_peak", "hotel": "uniform",
                        "hospital": "uniform", "mixed": "lunch"}

#: kept for backwards compatibility of ``except ConfigError``
ConfigError = ContractError


# =================================================================== contract
@dataclass(frozen=True)
class FloorSet:
    """``Floors`` (Section 3): a ``{"min","max"}`` range or an explicit list."""

    values: tuple[int, ...]
    is_range: bool = False

    @classmethod
    def from_json(cls, raw: Any, where: str) -> "FloorSet":
        if isinstance(raw, Mapping):
            lo, hi = int(raw["min"]), int(raw["max"])
            if hi < lo:                                                 # rule 4
                raise ContractError(f"{where}: range max ({hi}) must be >= min ({lo})")
            return cls(tuple(range(lo, hi + 1)), True)
        return cls(tuple(sorted(int(f) for f in raw)), False)

    def to_json(self) -> Any:
        if self.is_range:
            return {"min": self.values[0], "max": self.values[-1]}
        return list(self.values)

    @property
    def min(self) -> int:
        return self.values[0]

    @property
    def max(self) -> int:
        return self.values[-1]

    def __contains__(self, floor: object) -> bool:
        return floor in self._set

    def __iter__(self):
        return iter(self.values)

    def __len__(self) -> int:
        return len(self.values)

    @property
    def _set(self) -> frozenset:
        s = self.__dict__.get("_cache")
        if s is None:
            s = frozenset(self.values)
            object.__setattr__(self, "_cache", s)
        return s


@dataclass(frozen=True)
class BoardingTime:
    mean: float
    std: float
    min: float

    def draw(self, z: float) -> float:
        """Map a standard-normal draw ``z`` to a boarding time, clamped at ``min``."""
        return max(self.min, self.mean + self.std * z)


@dataclass(frozen=True)
class ElevatorConfig:
    """Static elevator data (Section 7)."""

    id: str
    floors: FloorSet
    initial_floor: int
    max_weight_kg: float
    max_persons: int
    door_open_s: float
    door_close_s: float
    max_speed_floors_per_s: float
    acceleration_floors_per_s2: float
    boarding_time_s: BoardingTime

    def serves(self, *floors: int) -> bool:
        return all(f in self.floors for f in floors)

    @property
    def min_floor(self) -> int:
        return self.floors.min

    @property
    def max_floor(self) -> int:
        return self.floors.max

    def physics(self) -> dict[str, float]:
        """Compact physics block understood by ``dd_core`` and the ESP32 firmware."""
        return {"vmax": self.max_speed_floors_per_s, "acc": self.acceleration_floors_per_s2,
                "door_open": self.door_open_s, "door_close": self.door_close_s,
                "board": self.boarding_time_s.mean}

    def to_json(self) -> dict:
        b = self.boarding_time_s
        return {"id": self.id, "floors": self.floors.to_json(), "initial_floor": self.initial_floor,
                "max_weight_kg": self.max_weight_kg, "max_persons": self.max_persons,
                "door_open_s": self.door_open_s, "door_close_s": self.door_close_s,
                "max_speed_floors_per_s": self.max_speed_floors_per_s,
                "acceleration_floors_per_s2": self.acceleration_floors_per_s2,
                "boarding_time_s": {"mean": b.mean, "std": b.std, "min": b.min}}


@dataclass(frozen=True)
class BuildingMetadata:
    building_type: Optional[str] = None
    lobby_floor: Optional[int] = None
    occupants: Optional[int] = None
    timezone: Optional[str] = None
    notes: Optional[str] = None

    def to_json(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v is not None}


@dataclass(frozen=True)
class BuildingConfig:
    name: str
    floors: FloorSet
    elevators: tuple[ElevatorConfig, ...]
    address: Optional[str] = None
    metadata: Optional[BuildingMetadata] = None

    @property
    def min_floor(self) -> int:
        return self.floors.min

    @property
    def max_floor(self) -> int:
        return self.floors.max

    @property
    def num_elevators(self) -> int:
        return len(self.elevators)

    @property
    def lobby_floor(self) -> int:
        """``metadata.lobby_floor``, else floor 0 if it exists, else the lowest floor."""
        if self.metadata is not None and self.metadata.lobby_floor is not None:
            return self.metadata.lobby_floor
        return 0 if 0 in self.floors else self.floors.min

    @property
    def building_type(self) -> Optional[str]:
        return self.metadata.building_type if self.metadata else None

    def served_floors(self) -> list[int]:
        """Building floors at which at least one elevator stops."""
        return [f for f in self.floors if any(f in e.floors for e in self.elevators)]

    def to_json(self) -> dict:
        out: dict[str, Any] = {"name": self.name}
        if self.address is not None:
            out["address"] = self.address
        out["floors"] = self.floors.to_json()
        if self.metadata is not None:
            out["metadata"] = self.metadata.to_json()
        out["elevators"] = [e.to_json() for e in self.elevators]
        return out


@dataclass(frozen=True)
class SimulationConfig:
    """Root of the contract (``SimulationConfig``): ``seed`` + ``building``."""

    seed: int
    building: BuildingConfig

    # ------------------------------------------------------------------ io
    @classmethod
    def from_dict(cls, data: Any) -> "SimulationConfig":
        """Schema validation, then the eight semantic rules of Section 13
        (rules 1-5 and 7 here; 6 and 8 per message via :meth:`check_request`
        and :meth:`check_response`)."""
        errors = schema_errors(data, "SimulationConfig")
        if errors:
            raise ContractError("config does not match the contract schema: " + "; ".join(errors[:8]))
        b = data["building"]
        floors = FloorSet.from_json(b["floors"], "building.floors")
        elevators = []
        seen: set[str] = set()
        for i, e in enumerate(b["elevators"]):
            where = f"building.elevators[{i}] ('{e['id']}')"
            if e["id"] in seen:                                         # rule 1
                raise ContractError(f"{where}: duplicate elevator id '{e['id']}'")
            seen.add(e["id"])
            ef = FloorSet.from_json(e["floors"], f"{where}.floors")      # rule 4
            outside = [f for f in ef if f not in floors]
            if outside:                                                 # rule 2
                raise ContractError(f"{where}: floors {outside} are not building floors")
            if e["initial_floor"] not in ef:                            # rule 3
                raise ContractError(f"{where}: initial_floor {e['initial_floor']} is not one of its floors")
            bt = e["boarding_time_s"]
            if bt["min"] > bt["mean"]:                                  # rule 5
                raise ContractError(f"{where}: boarding_time_s.min ({bt['min']}) must be <= mean ({bt['mean']})")
            elevators.append(ElevatorConfig(
                id=e["id"], floors=ef, initial_floor=int(e["initial_floor"]),
                max_weight_kg=float(e["max_weight_kg"]), max_persons=int(e["max_persons"]),
                door_open_s=float(e["door_open_s"]), door_close_s=float(e["door_close_s"]),
                max_speed_floors_per_s=float(e["max_speed_floors_per_s"]),
                acceleration_floors_per_s2=float(e["acceleration_floors_per_s2"]),
                boarding_time_s=BoardingTime(float(bt["mean"]), float(bt["std"]), float(bt["min"]))))
        meta = None
        if "metadata" in b:
            m = b["metadata"]
            meta = BuildingMetadata(**m)
            if meta.lobby_floor is not None and meta.lobby_floor not in floors:   # rule 7
                raise ContractError(f"building.metadata.lobby_floor {meta.lobby_floor} is not a building floor")
        building = BuildingConfig(name=b["name"], floors=floors, elevators=tuple(elevators),
                                  address=b.get("address"), metadata=meta)
        return cls(seed=int(data["seed"]), building=building)

    @classmethod
    def load(cls, path: str | Path) -> "SimulationConfig":
        path = Path(path)
        if not path.exists():
            raise ContractError(f"config file not found: {path}")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ContractError(f"{path}: invalid JSON ({exc})") from exc
        return cls.from_dict(data)

    def to_dict(self) -> dict:
        return {"seed": self.seed, "building": self.building.to_json()}

    def with_seed(self, seed: int) -> "SimulationConfig":
        return replace(self, seed=int(seed))

    # ------------------------------------------------------------- queries
    @property
    def elevators(self) -> tuple[ElevatorConfig, ...]:
        return self.building.elevators

    def elevator(self, elevator_id: str) -> ElevatorConfig:
        for e in self.building.elevators:
            if e.id == elevator_id:
                return e
        raise ContractError(f"unknown elevator id '{elevator_id}'")

    def serving(self, src: int, dst: int) -> list[ElevatorConfig]:
        """Elevators whose floor set contains both ``src`` and ``dst``."""
        return [e for e in self.building.elevators if e.serves(src, dst)]

    # ----------------------------------------------------- message rules
    def check_request(self, req: Mapping) -> Mapping:
        """Schema ``Request`` + rule 6: ``src != dst`` and at least one
        elevator stops at both floors."""
        validate(req, "Request")
        rid, src, dst = req["request_id"], req["src"], req["dst"]
        if src == dst:
            raise ContractError(f"request {rid}: src == dst ({src})")
        if not self.serving(src, dst):
            raise ContractError(f"request {rid}: no elevator stops at both {src} and {dst}")
        return req

    def check_response(self, req: Mapping, resp: Mapping) -> Mapping:
        """Schema ``Response`` + rule 8: the assigned elevator stops at both
        ``src`` and ``dst`` of the request it answers."""
        validate(resp, "Response")
        if resp["request_id"] != req["request_id"]:
            raise ContractError(f"response answers '{resp['request_id']}', expected '{req['request_id']}'")
        e = self.elevator(resp["elevator_id"])
        if not e.serves(req["src"], req["dst"]):
            raise ContractError(f"response {resp['request_id']}: elevator {e.id} does not stop at both "
                                f"{req['src']} and {req['dst']}")
        return resp

    def check_state(self, state: Mapping) -> Mapping:
        validate(state, "ElevatorState")
        self.elevator(state["elevator_id"])
        return state


def load_config(path: str | Path) -> SimulationConfig:
    return SimulationConfig.load(path)


# ==================================================================== runtime
@dataclass(frozen=True)
class SimulationSpec:
    #: arrival window (s) for generated traffic; ``None`` = last request time
    duration_sec: Optional[float] = 1800.0
    time_step_sec: float = 0.05
    drain: bool = True
    max_drain_sec: float = 3600.0
    allocation_mode: str = "LOCAL"
    algorithm: str = "DD"
    #: command line of the external allocator (``allocation_mode == "EXTERNAL"``)
    allocator_cmd: Optional[str] = None


@dataclass(frozen=True)
class TrafficSpec:
    #: ``None`` = derived from ``building.metadata.building_type``
    profile: Optional[str] = None
    #: ``None`` = derived from ``building.metadata.occupants``
    arrival_rate_per_min: Optional[float] = None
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
    output_csv: str = "data/output.csv"
    summary_json: str = "data/output_summary.json"


def default_profile(building: BuildingConfig) -> str:
    return PROFILE_FOR_BUILDING.get(building.building_type or "", "up_peak")


def default_rate(building: BuildingConfig) -> float:
    """Arrivals/min hint: 1 % of ``occupants`` per minute (clamped), else 12."""
    occ = building.metadata.occupants if building.metadata else None
    if not occ:
        return 12.0
    return round(min(60.0, max(1.0, occ / 100.0)), 2)


@dataclass(frozen=True)
class SimConfig:
    """Contract configuration + this project's runtime settings."""

    contract: SimulationConfig
    simulation: SimulationSpec = field(default_factory=SimulationSpec)
    traffic: TrafficSpec = field(default_factory=TrafficSpec)
    esp32: Esp32Spec = field(default_factory=Esp32Spec)
    output: OutputSpec = field(default_factory=OutputSpec)

    def __post_init__(self) -> None:
        self.validate()

    @classmethod
    def load(cls, path: str | Path, **sections: Mapping[str, Any]) -> "SimConfig":
        return cls(SimulationConfig.load(path)).with_overrides(**sections)

    @classmethod
    def from_dict(cls, data: Mapping, **sections: Mapping[str, Any]) -> "SimConfig":
        return cls(SimulationConfig.from_dict(data)).with_overrides(**sections)

    # ------------------------------------------------------------ shortcuts
    @property
    def building(self) -> BuildingConfig:
        return self.contract.building

    @property
    def elevators(self) -> tuple[ElevatorConfig, ...]:
        return self.contract.building.elevators

    @property
    def seed(self) -> int:
        return self.contract.seed

    @property
    def profile(self) -> str:
        return self.traffic.profile or default_profile(self.building)

    @property
    def rate(self) -> float:
        return self.traffic.arrival_rate_per_min or default_rate(self.building)

    def with_overrides(self, **sections: Mapping[str, Any]) -> "SimConfig":
        """Copy with fields replaced, e.g. ``simulation={'algorithm': 'FCFS'}``.
        ``seed=<int>`` replaces the contract seed."""
        seed = sections.pop("seed", None)
        unknown = set(sections) - {"simulation", "traffic", "esp32", "output"}
        if unknown:
            raise ConfigError(f"unknown runtime section(s): {sorted(unknown)}")
        updated: dict[str, Any] = {}
        for name, vals in sections.items():
            if not vals:
                continue
            spec = getattr(self, name)
            bad = set(vals) - set(spec.__dataclass_fields__)
            if bad:
                raise ConfigError(f"unknown key(s) in '{name}': {sorted(bad)}")
            updated[name] = replace(spec, **vals)
        if seed is not None:
            updated["contract"] = self.contract.with_seed(seed)
        return replace(self, **updated) if updated else self

    def validate(self) -> None:
        s, t, h = self.simulation, self.traffic, self.esp32
        if s.duration_sec is not None and s.duration_sec <= 0:
            raise ConfigError("simulation.duration_sec must be > 0")
        if not (0 < s.time_step_sec <= 1.0):
            raise ConfigError("simulation.time_step_sec must be in (0, 1]")
        if s.max_drain_sec < 0:
            raise ConfigError("simulation.max_drain_sec must be >= 0")
        if s.algorithm not in ALGORITHMS:
            raise ConfigError(f"simulation.algorithm must be one of {ALGORITHMS}")
        if s.allocation_mode not in ALLOCATION_MODES:
            raise ConfigError(f"simulation.allocation_mode must be one of {ALLOCATION_MODES}")
        if s.allocation_mode == "EXTERNAL" and not s.allocator_cmd:
            raise ConfigError("simulation.allocator_cmd is required when allocation_mode is EXTERNAL")
        if t.profile is not None and t.profile not in TRAFFIC_PROFILES:
            raise ConfigError(f"traffic.profile must be one of {TRAFFIC_PROFILES}")
        if t.arrival_rate_per_min is not None and t.arrival_rate_per_min <= 0:
            raise ConfigError("traffic.arrival_rate_per_min must be > 0")
        if not (0.0 <= t.lunch_lobby_share <= 1.0):
            raise ConfigError("traffic.lunch_lobby_share must be in [0, 1]")
        if h.transport not in TRANSPORTS:
            raise ConfigError(f"esp32.transport must be one of {TRANSPORTS}")
        if h.timeout_sec <= 0:
            raise ConfigError("esp32.timeout_sec must be > 0")


