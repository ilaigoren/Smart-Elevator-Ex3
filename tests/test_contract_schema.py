"""CONTRACT.md schema + the eight semantic rules of Section 13."""
import copy
import json
import re

import pytest

from src.core.config import SimulationConfig
from src.core.contract import ContractError, schema, schema_errors, validate
from tests.conftest import example_contract, small_contract


def test_schema_file_is_the_one_published_in_the_contract(repo_root):
    text = (repo_root / "CONTRACT.md").read_text(encoding="utf-8")
    published = json.loads(re.findall(r"```json\n(.*?)```", text, re.S)[0])
    assert schema() == published
    from jsonschema import Draft202012Validator
    Draft202012Validator.check_schema(schema())
    assert schema()["$schema"] == "https://json-schema.org/draft/2020-12/schema"


def test_example_config_from_the_contract_is_valid(repo_root):
    text = (repo_root / "CONTRACT.md").read_text(encoding="utf-8")
    published = json.loads(re.findall(r"```json\n(.*?)```", text, re.S)[1])
    assert published == example_contract()
    cfg = SimulationConfig.from_dict(published)
    assert cfg.seed == 42 and cfg.building.min_floor == -2 and cfg.building.max_floor == 20
    e1, e2 = cfg.elevators
    assert -2 in e1.floors and e1.floors.is_range
    assert not e2.floors.is_range and 5 not in e2.floors and e2.serves(0, 20) and not e2.serves(0, 5)
    assert cfg.to_dict() == published                                   # lossless round trip


def test_repository_config_is_contract_valid(repo_root):
    raw = json.loads((repo_root / "data/sim_config.json").read_text(encoding="utf-8"))
    assert schema_errors(raw) == []
    cfg = SimulationConfig.from_dict(raw)
    assert cfg.building.min_floor < 0                                   # basement floors
    assert any(not e.floors.is_range for e in cfg.elevators)            # an express car


# ------------------------------------------------------------- schema level
def _with(path, value, base=None):
    d = copy.deepcopy(base or example_contract())
    node = d
    for k in path[:-1]:
        node = node[k]
    node[path[-1]] = value
    return d


@pytest.mark.parametrize("path", [
    ("extra",),
    ("building", "extra"),
    ("building", "metadata", "extra"),
    ("building", "elevators", 0, "extra"),
    ("building", "elevators", 0, "boarding_time_s", "extra"),
    ("building", "floors", "extra"),
])
def test_extra_keys_rejected_everywhere(path):
    with pytest.raises(ContractError, match="Additional properties|not valid under any"):
        SimulationConfig.from_dict(_with(path, 1))


@pytest.mark.parametrize("path,value", [
    (("seed",), "42"),
    (("seed",), 4.5),
    (("seed",), True),
    (("building", "name"), ""),
    (("building", "floors"), {"min": 0}),
    (("building", "floors"), []),
    (("building", "floors"), [0, 1, 1]),
    (("building", "floors"), [0, 1.5]),
    (("building", "elevators"), []),
    (("building", "metadata", "building_type"), "castle"),
    (("building", "metadata", "occupants"), -1),
    (("building", "elevators", 0, "id"), 1),
    (("building", "elevators", 0, "max_persons"), 0),
    (("building", "elevators", 0, "max_weight_kg"), 0),
    (("building", "elevators", 0, "door_open_s"), -0.1),
    (("building", "elevators", 0, "max_speed_floors_per_s"), 0),
    (("building", "elevators", 0, "acceleration_floors_per_s2"), "fast"),
    (("building", "elevators", 0, "boarding_time_s"), {"mean": 1.0, "std": 0.1}),
    (("building", "elevators", 0, "boarding_time_s", "mean"), 0),
    (("building", "elevators", 0, "boarding_time_s", "std"), -1),
])
def test_invalid_types_and_values_rejected(path, value):
    with pytest.raises(ContractError, match="schema"):
        SimulationConfig.from_dict(_with(path, value))


def test_missing_required_keys_rejected():
    for key in ("seed", "building"):
        d = example_contract()
        del d[key]
        with pytest.raises(ContractError, match="required"):
            SimulationConfig.from_dict(d)
    d = example_contract()
    del d["building"]["elevators"][1]["boarding_time_s"]
    with pytest.raises(ContractError, match="boarding_time_s"):
        SimulationConfig.from_dict(d)


def test_optional_parts_may_be_omitted():
    d = example_contract()
    del d["building"]["metadata"], d["building"]["address"]
    cfg = SimulationConfig.from_dict(d)
    assert cfg.building.metadata is None and cfg.building.lobby_floor == 0


def test_both_floor_formats_and_negative_floors():
    d = small_contract()
    d["building"]["floors"] = [-3, -1, 0, 4, 8]
    d["building"]["metadata"]["lobby_floor"] = -1
    d["building"]["elevators"][0]["floors"] = {"min": -1, "max": 0}
    d["building"]["elevators"][0]["initial_floor"] = -1
    d["building"]["elevators"][1]["floors"] = [8, -3, 0]
    d["building"]["elevators"][1]["initial_floor"] = 8
    d["building"]["elevators"][2]["floors"] = [0]
    cfg = SimulationConfig.from_dict(d)
    assert cfg.building.floors.values == (-3, -1, 0, 4, 8)
    assert cfg.elevators[0].floors.values == (-1, 0)
    assert cfg.elevators[1].floors.values == (-3, 0, 8) and cfg.elevators[1].floors.to_json() == [-3, 0, 8]
    assert cfg.building.lobby_floor == -1


@pytest.mark.parametrize("definition,obj,ok", [
    ("Request", {"request_id": "R1", "time_s": 3.1, "src": 0, "dst": 7}, True),
    ("Request", {"request_id": "R1", "time_s": 3.1, "src": 0, "dst": 7, "x": 1}, False),
    ("Request", {"request_id": "", "time_s": 3.1, "src": 0, "dst": 7}, False),
    ("Request", {"request_id": "R1", "time_s": -1, "src": 0, "dst": 7}, False),
    ("Request", {"request_id": "R1", "time_s": 1, "src": 0.5, "dst": 7}, False),
    ("Response", {"request_id": "R1", "elevator_id": "E1"}, True),
    ("Response", {"request_id": "R1", "elevator_id": 1}, False),
    ("Response", {"request_id": "R1", "elevator_id": "E1", "cost": 3}, False),
    ("ElevatorState", {"elevator_id": "E1", "time_s": 0, "floor": -2, "queue": []}, True),
    ("ElevatorState", {"elevator_id": "E1", "time_s": 0, "floor": 3, "queue": [5, 1],
                       "persons": 2, "load_kg": 150.5}, True),
    ("ElevatorState", {"elevator_id": "E1", "time_s": 0, "floor": 3}, False),
    ("ElevatorState", {"elevator_id": "E1", "time_s": 0, "floor": 3.5, "queue": []}, False),
    ("ElevatorState", {"elevator_id": "E1", "time_s": 0, "floor": 3, "queue": [], "persons": -1}, False),
    ("ElevatorState", {"elevator_id": "E1", "time_s": 0, "floor": 3, "queue": [], "door": "open"}, False),
    ("OutputCsvRow", {"request_id": "R1", "time_s": 1, "src": 0, "dst": 7, "elevator_id": "E1",
                      "event": "ASSIGN", "floor": 0}, True),
    ("OutputCsvRow", {"request_id": "R1", "time_s": 1, "src": 0, "dst": 7, "elevator_id": "E1",
                      "event": "ARRIVE", "floor": 0}, False),
])
def test_message_definitions(definition, obj, ok):
    if ok:
        validate(obj, definition)
    else:
        with pytest.raises(ContractError):
            validate(obj, definition)


# --------------------------------------------------- Section 13 rules 1..8
def test_rule1_unique_elevator_ids():
    d = example_contract()
    d["building"]["elevators"][1]["id"] = "E1"
    with pytest.raises(ContractError, match="duplicate elevator id 'E1'"):
        SimulationConfig.from_dict(d)


def test_rule2_elevator_floors_subset_of_building():
    d = example_contract()
    d["building"]["elevators"][1]["floors"] = [0, 10, 21]
    with pytest.raises(ContractError, match=r"floors \[21\] are not building floors"):
        SimulationConfig.from_dict(d)
    d = example_contract()
    d["building"]["elevators"][0]["floors"] = {"min": -3, "max": 20}
    with pytest.raises(ContractError, match="not building floors"):
        SimulationConfig.from_dict(d)


def test_rule3_initial_floor_is_an_elevator_floor():
    d = example_contract()
    d["building"]["elevators"][1]["initial_floor"] = 5          # E2 skips floor 5
    with pytest.raises(ContractError, match="initial_floor 5"):
        SimulationConfig.from_dict(d)


@pytest.mark.parametrize("where", ["building", "elevator"])
def test_rule4_range_max_at_least_min(where):
    d = example_contract()
    if where == "building":
        d["building"]["floors"] = {"min": 5, "max": 1}
    else:
        d["building"]["elevators"][0]["floors"] = {"min": 5, "max": 1}
    with pytest.raises(ContractError, match=r"max \(1\) must be >= min \(5\)"):
        SimulationConfig.from_dict(d)
    d = example_contract()
    d["building"]["floors"] = {"min": 3, "max": 3}
    d["building"]["metadata"]["lobby_floor"] = 3
    for e in d["building"]["elevators"]:
        e["floors"], e["initial_floor"] = [3], 3
    assert SimulationConfig.from_dict(d).building.floors.values == (3,)        # max == min is fine


def test_rule5_boarding_min_not_above_mean():
    d = example_contract()
    d["building"]["elevators"][0]["boarding_time_s"] = {"mean": 1.0, "std": 0.2, "min": 1.5}
    with pytest.raises(ContractError, match=r"min \(1.5\) must be <= mean \(1.0\)"):
        SimulationConfig.from_dict(d)


def test_rule6_requests(example):
    example.check_request({"request_id": "R1", "time_s": 0, "src": -2, "dst": 20})
    example.check_request({"request_id": "R2", "time_s": 0, "src": 10, "dst": 20})
    with pytest.raises(ContractError, match="src == dst"):
        example.check_request({"request_id": "R3", "time_s": 0, "src": 4, "dst": 4})
    with pytest.raises(ContractError, match="no elevator stops"):
        example.check_request({"request_id": "R4", "time_s": 0, "src": 0, "dst": 21})
    with pytest.raises(ContractError, match="schema|Request"):
        example.check_request({"request_id": "R5", "time_s": 0, "src": 0, "dst": 3, "extra": 1})
    # only E2 is removed -> floor 5 trips still served by E1; with E1 removed they are not
    d = example_contract()
    d["building"]["elevators"] = d["building"]["elevators"][1:]
    express_only = SimulationConfig.from_dict(d)
    with pytest.raises(ContractError, match="no elevator stops at both 0 and 5"):
        express_only.check_request({"request_id": "R6", "time_s": 0, "src": 0, "dst": 5})


def test_rule7_lobby_is_a_building_floor():
    d = example_contract()
    d["building"]["metadata"]["lobby_floor"] = 30
    with pytest.raises(ContractError, match="lobby_floor 30"):
        SimulationConfig.from_dict(d)


def test_rule8_response_elevator_serves_src_and_dst(example):
    req = {"request_id": "R1", "time_s": 0, "src": 0, "dst": 5}
    example.check_response(req, {"request_id": "R1", "elevator_id": "E1"})
    with pytest.raises(ContractError, match="E2 does not stop at both 0 and 5"):
        example.check_response(req, {"request_id": "R1", "elevator_id": "E2"})
    with pytest.raises(ContractError, match="unknown elevator"):
        example.check_response(req, {"request_id": "R1", "elevator_id": "E9"})
    with pytest.raises(ContractError, match="expected 'R1'"):
        example.check_response(req, {"request_id": "R2", "elevator_id": "E1"})


def test_missing_and_malformed_files(tmp_path):
    with pytest.raises(ContractError, match="not found"):
        SimulationConfig.load(tmp_path / "nope.json")
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(ContractError, match="invalid JSON"):
        SimulationConfig.load(bad)
