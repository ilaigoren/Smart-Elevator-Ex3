"""Runtime settings wrapper (SimConfig) around the contract SimulationConfig."""
import pytest

from src.core.config import ConfigError, SimConfig, default_profile, default_rate
from tests.conftest import example_contract


def test_repository_config_loads_with_runtime_defaults(repo_root):
    cfg = SimConfig.load(repo_root / "data" / "sim_config.json")
    assert cfg.building.num_elevators == 4 and cfg.seed == 42
    assert cfg.simulation.algorithm == "DD" and cfg.simulation.allocation_mode == "LOCAL"
    assert cfg.profile == "up_peak"                       # metadata.building_type = office
    assert cfg.rate == 12.0                               # 1 % of 1200 occupants per minute
    assert cfg.output.output_csv == "data/output.csv"


@pytest.mark.parametrize("section,key,value,msg", [
    ("simulation", "algorithm", "GREEDY", "algorithm"),
    ("simulation", "allocation_mode", "CLOUD", "allocation_mode"),
    ("simulation", "time_step_sec", 5, "time_step"),
    ("simulation", "duration_sec", 0, "duration"),
    ("traffic", "profile", "weekend", "profile"),
    ("traffic", "arrival_rate_per_min", -1, "arrival_rate"),
    ("esp32", "transport", "ZIGBEE", "transport"),
])
def test_invalid_runtime_values_rejected(cfg, section, key, value, msg):
    with pytest.raises(ConfigError, match=msg):
        cfg.with_overrides(**{section: {key: value}})


def test_unknown_runtime_key_rejected(cfg):
    with pytest.raises(ConfigError, match="unknown key"):
        cfg.with_overrides(simulation={"floors": 10})
    with pytest.raises(ConfigError, match="unknown runtime section"):
        cfg.with_overrides(building={"name": "x"})


def test_external_mode_needs_a_command(cfg):
    with pytest.raises(ConfigError, match="allocator_cmd"):
        cfg.with_overrides(simulation={"allocation_mode": "EXTERNAL"})
    c = cfg.with_overrides(simulation={"allocation_mode": "EXTERNAL", "allocator_cmd": "python -m src.algorithm"})
    assert c.simulation.allocator_cmd


def test_overrides_and_seed(cfg):
    assert cfg.with_overrides(simulation={"algorithm": "SCAN"}).simulation.algorithm == "SCAN"
    assert cfg.with_overrides(seed=99).seed == 99 and cfg.seed == 7


def test_metadata_hints():
    c = SimConfig.from_dict(example_contract())
    assert default_profile(c.building) == "up_peak" and default_rate(c.building) == 9.0
    d = example_contract()
    d["building"]["metadata"] = {"building_type": "residential"}
    c = SimConfig.from_dict(d)
    assert c.profile == "down_peak" and c.rate == 12.0
