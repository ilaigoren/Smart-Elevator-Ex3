import json

import pytest

from src.core.config import ConfigError, SimConfig


def test_repository_config_loads(repo_root):
    cfg = SimConfig.load(repo_root / "data" / "sim_config.json")
    assert cfg.building.num_elevators >= 1
    assert cfg.simulation.algorithm in ("DD", "SCAN", "FCFS")
    assert set(cfg.elevator.to_params()) == {"speed", "door_open", "door_close", "transfer", "accel"}


@pytest.mark.parametrize("section,key,value,msg", [
    ("building", "max_floor", -1, "max_floor"),
    ("building", "num_elevators", 0, "num_elevators"),
    ("building", "lobby_floor", 99, "lobby_floor"),
    ("elevator", "capacity", 0, "capacity"),
    ("elevator", "speed_floors_per_sec", 0, "speed"),
    ("elevator", "door_open_time", -1, "door_open_time"),
    ("simulation", "algorithm", "GREEDY", "algorithm"),
    ("simulation", "allocation_mode", "CLOUD", "allocation_mode"),
    ("simulation", "time_step_sec", 5, "time_step"),
    ("traffic", "profile", "weekend", "profile"),
    ("esp32", "transport", "ZIGBEE", "transport"),
])
def test_invalid_values_rejected(section, key, value, msg):
    with pytest.raises(ConfigError, match=msg):
        SimConfig.from_dict({section: {key: value}})


def test_unknown_key_rejected():
    with pytest.raises(ConfigError, match="unknown key"):
        SimConfig.from_dict({"building": {"floors": 10}})


def test_missing_file(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        SimConfig.load(tmp_path / "nope.json")


def test_overrides_are_validated(cfg):
    assert cfg.with_overrides(simulation={"algorithm": "SCAN"}).simulation.algorithm == "SCAN"
    with pytest.raises(ConfigError):
        cfg.with_overrides(simulation={"algorithm": "BAD"})


def test_round_trip(tmp_path, cfg):
    p = tmp_path / "c.json"
    p.write_text(json.dumps(cfg.to_dict()))
    assert SimConfig.load(p) == cfg
