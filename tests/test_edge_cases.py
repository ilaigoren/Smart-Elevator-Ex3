"""Edge-case audit against ``CONTRACT.md`` and the assignment requirements.

1. Negative schema + Section 13 semantic validation.
2. Express elevators and basement floors (``data/example.config.json``).
3. Burst overload: many simultaneous calls, persons/weight limits, no deadlock.
4. Strict ``requests.csv`` / ``output.csv`` invariants.
5. Determinism and standalone CLI decoupling (generator, simulator, allocator).
"""
from __future__ import annotations

import copy
import json
import subprocess
import sys

import pytest

from src.algorithm import AllocatorService
from src.algorithm.__main__ import run as run_allocator_jsonl
from src.core.allocator import ALLOCATORS, NoServingElevator, make_allocator
from src.core.config import BoardingTime, SimulationConfig
from src.core.contract import (OUTPUT_HEADER, REQUESTS_HEADER, ContractError, check_output_consistency,
                               parse_output_csv, parse_requests_csv, requests_csv, schema_errors)
from src.core.models import CallRequest
from src.generator.request_generator import RequestGenerator
from src.simulator.engine import Simulator

from .conftest import EXAMPLE_CONFIG, ROOT, elevator_json, example_contract, make_cfg, small_contract

ALGOS = ("DD", "SCAN", "FCFS")
EXPRESS_ONLY_FLOORS = {-2, -1, 1, 2, 3, 4, 5, 6, 7, 8, 9}


def _cfg_err(data: dict) -> str:
    with pytest.raises(ContractError) as exc:
        SimulationConfig.from_dict(data)
    return str(exc.value)


# ======================================================================
# 1. Negative schema & semantic validation
# ======================================================================
class TestUnknownKeys:
    @pytest.mark.parametrize("where", ["root", "building", "metadata", "elevator", "boarding_time_s",
                                       "floors_range"])
    def test_config_rejects_extra_key(self, where):
        data = example_contract()
        target = {"root": data, "building": data["building"], "metadata": data["building"]["metadata"],
                  "elevator": data["building"]["elevators"][0],
                  "boarding_time_s": data["building"]["elevators"][0]["boarding_time_s"],
                  "floors_range": data["building"]["floors"]}[where]
        target["surprise"] = 1
        assert "surprise" in _cfg_err(data) or "additional" in _cfg_err(data).lower()

    def test_valid_example_has_no_errors(self):
        assert schema_errors(example_contract()) == []

    @pytest.mark.parametrize("definition,msg", [
        ("Request", {"request_id": "R1", "time_s": 0.0, "src": 0, "dst": 5}),
        ("Response", {"request_id": "R1", "elevator_id": "E1"}),
        ("ElevatorState", {"elevator_id": "E1", "time_s": 0.0, "floor": 0, "queue": [], "persons": 0,
                           "load_kg": 0.0}),
    ])
    def test_message_rejects_extra_key(self, definition, msg):
        assert schema_errors(msg, definition) == []
        assert schema_errors(dict(msg, extra=True), definition)

    def test_service_rejects_messages_with_extra_keys(self, example):
        svc = AllocatorService(example)
        with pytest.raises(ContractError):
            svc.handle({"request_id": "R1", "time_s": 0.0, "src": 0, "dst": 5, "priority": 1})
        with pytest.raises(ContractError):
            svc.handle({"elevator_id": "E1", "time_s": 0.0, "floor": 0, "queue": [], "speed": 1.0})

    def test_response_with_extra_key_rejected(self, example):
        req = {"request_id": "R1", "time_s": 0.0, "src": 0, "dst": 5}
        with pytest.raises(ContractError):
            example.check_response(req, {"request_id": "R1", "elevator_id": "E1", "cost": 3})


class TestSemanticRules:
    def test_duplicate_elevator_ids(self):
        data = example_contract()
        data["building"]["elevators"][1]["id"] = "E1"
        assert "duplicate" in _cfg_err(data)

    def test_elevator_floors_not_subset(self):
        data = example_contract()
        data["building"]["elevators"][1]["floors"] = [0, 10, 21]
        assert "not building floors" in _cfg_err(data)

    def test_elevator_range_floors_not_subset(self):
        data = example_contract()
        data["building"]["elevators"][0]["floors"] = {"min": -3, "max": 20}
        assert "not building floors" in _cfg_err(data)

    def test_initial_floor_not_served(self):
        data = example_contract()
        data["building"]["elevators"][1]["initial_floor"] = 5          # express car skips 5
        assert "initial_floor" in _cfg_err(data)

    @pytest.mark.parametrize("path", ["building", "elevator"])
    def test_range_max_below_min(self, path):
        data = example_contract()
        target = data["building"] if path == "building" else data["building"]["elevators"][0]
        target["floors"] = {"min": 5, "max": 2}
        assert "max" in _cfg_err(data)

    def test_boarding_min_above_mean(self):
        data = example_contract()
        data["building"]["elevators"][0]["boarding_time_s"] = {"mean": 1.0, "std": 0.1, "min": 1.5}
        assert "boarding_time_s.min" in _cfg_err(data)

    def test_boarding_min_equal_mean_ok(self):
        data = example_contract()
        data["building"]["elevators"][0]["boarding_time_s"] = {"mean": 1.0, "std": 0.0, "min": 1.0}
        SimulationConfig.from_dict(data)

    @pytest.mark.parametrize("lobby", [-3, 21])
    def test_lobby_outside_building(self, lobby):
        data = example_contract()
        data["building"]["metadata"]["lobby_floor"] = lobby
        assert "lobby_floor" in _cfg_err(data)

    @pytest.mark.parametrize("floors", [[], [1, 1, 2]])
    def test_floor_array_empty_or_duplicate(self, floors):
        data = example_contract()
        data["building"]["elevators"][1]["floors"] = floors
        _cfg_err(data)

    def test_no_elevators(self):
        data = example_contract()
        data["building"]["elevators"] = []
        _cfg_err(data)

    @pytest.mark.parametrize("key,value", [("max_persons", 0), ("max_weight_kg", 0),
                                           ("max_speed_floors_per_s", 0), ("acceleration_floors_per_s2", 0),
                                           ("door_open_s", -1), ("initial_floor", 1.5)])
    def test_bad_elevator_numbers(self, key, value):
        data = example_contract()
        data["building"]["elevators"][0][key] = value
        _cfg_err(data)

    def test_request_src_equals_dst(self, example):
        with pytest.raises(ContractError, match="src == dst"):
            example.check_request({"request_id": "R1", "time_s": 0.0, "src": 3, "dst": 3})

    def test_request_unserved_pair(self):
        data = small_contract(n_cars=0)
        data["building"]["floors"] = {"min": 0, "max": 20}
        data["building"]["elevators"] = [elevator_json("E1", floors={"min": 0, "max": 5}),
                                         elevator_json("E2", floors=[0, 10, 11, 12, 13, 14, 15])]
        cfg = SimulationConfig.from_dict(data)
        for src, dst in [(3, 15), (15, 3), (7, 0), (0, 20)]:
            with pytest.raises(ContractError, match="no elevator"):
                cfg.check_request({"request_id": "R1", "time_s": 0.0, "src": src, "dst": dst})
        cfg.check_request({"request_id": "R1", "time_s": 0.0, "src": 0, "dst": 12})

    def test_request_floor_outside_building(self, example):
        with pytest.raises(ContractError):
            example.check_request({"request_id": "R1", "time_s": 0.0, "src": -5, "dst": 3})

    def test_negative_request_time(self, example):
        with pytest.raises(ContractError):
            example.check_request({"request_id": "R1", "time_s": -0.1, "src": 0, "dst": 3})

    def test_response_rule8(self, example):
        req = {"request_id": "R1", "time_s": 0.0, "src": -2, "dst": 15}
        example.check_response(req, {"request_id": "R1", "elevator_id": "E1"})
        with pytest.raises(ContractError, match="does not stop"):
            example.check_response(req, {"request_id": "R1", "elevator_id": "E2"})
        with pytest.raises(ContractError):
            example.check_response(req, {"request_id": "R1", "elevator_id": "E9"})
        with pytest.raises(ContractError):
            example.check_response(req, {"request_id": "R2", "elevator_id": "E1"})

    def test_state_unknown_elevator(self, example):
        with pytest.raises(ContractError):
            example.check_state({"elevator_id": "E9", "time_s": 0.0, "floor": 0, "queue": []})

    def test_simulator_rejects_duplicate_and_invalid_requests(self, example_cfg):
        with pytest.raises(ValueError):
            Simulator(example_cfg, [CallRequest("R1", 0.0, 0, 5), CallRequest("R1", 1.0, 0, 6)])
        with pytest.raises(ContractError):
            Simulator(example_cfg, [CallRequest("R1", 0.0, 0, 25)])


class TestAllocatorEligibility:
    """Rule 8: whatever the car states look like, the chosen car serves both floors."""

    @pytest.mark.parametrize("algo", ALGOS)
    def test_never_picks_non_serving_car(self, example, algo):
        alloc = make_allocator(algo, example)
        floors = list(example.building.floors)
        # E2 idle and right at the caller's floor; E1 far away and overloaded
        for src in floors:
            for dst in floors:
                if src == dst:
                    continue
                states = [
                    {"id": 0, "pos": 20.0, "dir": 1, "moving": False, "v": 0.0, "busy": 50.0, "cap": 13,
                     "riders": [20] * 12, "waiting": [[19, -2]] * 5, "phys": example.elevators[0].physics()},
                    {"id": 1, "pos": 10.0, "dir": 0, "moving": False, "v": 0.0, "busy": 0.0, "cap": 20,
                     "riders": [], "waiting": [], "phys": example.elevators[1].physics()},
                ]
                chosen = example.elevators[alloc.select(CallRequest("R", 0.0, src, dst), states)]
                assert chosen.serves(src, dst), (algo, src, dst, chosen.id)

    @pytest.mark.parametrize("algo", ALGOS)
    def test_no_serving_car_raises(self, algo):
        data = small_contract(n_cars=0)
        data["building"]["floors"] = {"min": 0, "max": 20}
        data["building"]["elevators"] = [elevator_json("E1", floors={"min": 0, "max": 5})]
        cfg = SimulationConfig.from_dict(data)
        st = [{"id": 0, "pos": 0.0, "dir": 0, "moving": False, "v": 0.0, "busy": 0.0, "cap": 8,
               "riders": [], "waiting": []}]
        with pytest.raises(NoServingElevator):
            make_allocator(algo, cfg).select(CallRequest("R", 0.0, 0, 15), st)

    def test_every_registered_algorithm_checked(self):
        assert set(ALLOCATORS) == set(ALGOS)


# ======================================================================
# 2. Express elevators & basement floors
# ======================================================================
def _run(cfg, requests, check=None):
    sim = Simulator(cfg, requests)
    try:
        guard = 0
        while not sim.finished():
            sim.step()
            if check:
                check(sim)
            guard += 1
            assert guard < 2_000_000
        return sim.result()
    finally:
        sim.close()


def _example_requests(n=150, seed=11):
    data = example_contract()
    data["seed"] = seed
    return RequestGenerator(SimulationConfig.from_dict(data), "uniform", rate_per_min=20.0,
                            count=n).generate()


class TestExpressAndBasement:
    @pytest.mark.parametrize("algo", ALGOS)
    def test_low_floor_trips_only_on_e1(self, algo):
        reqs = _example_requests()
        reqs += [CallRequest("X1", 0.0, -2, 15), CallRequest("X2", 0.5, 15, -1), CallRequest("X3", 1.0, 0, 5),
                 CallRequest("X4", 1.5, 9, 10), CallRequest("X5", 2.0, -1, -2)]
        cfg = make_cfg(example_contract(), simulation={"algorithm": algo, "duration_sec": None})
        res = _run(cfg, reqs)
        rows = parse_output_csv(res.metrics.output_csv())
        by_req = check_output_consistency(rows)
        assert len(by_req) == len(reqs)
        assert any(r["src"] in EXPRESS_ONLY_FLOORS or r["dst"] in EXPRESS_ONLY_FLOORS for r in rows)
        for rid, ev in by_req.items():
            a = ev["ASSIGN"]
            if a["src"] in EXPRESS_ONLY_FLOORS or a["dst"] in EXPRESS_ONLY_FLOORS:
                assert a["elevator_id"] == "E1", (rid, a)
            assert cfg.contract.elevator(a["elevator_id"]).serves(a["src"], a["dst"])

    def test_express_car_actually_used(self):
        cfg = make_cfg(example_contract(), simulation={"duration_sec": None})
        res = _run(cfg, _example_requests())
        assert "E2" in {r["elevator_id"] for r in parse_output_csv(res.metrics.output_csv())}

    def test_external_allocator_respects_express(self, tmp_path):
        reqs = _example_requests(40)
        cfg = make_cfg(example_contract(), simulation={"duration_sec": None, "allocation_mode": "EXTERNAL",
                                                       "allocator_cmd": "python -m src.algorithm"})
        res = _run(cfg, reqs)
        for ev in check_output_consistency(parse_output_csv(res.metrics.output_csv())).values():
            a = ev["ASSIGN"]
            if a["src"] in EXPRESS_ONLY_FLOORS or a["dst"] in EXPRESS_ONLY_FLOORS:
                assert a["elevator_id"] == "E1"


class TestBoardingTime:
    def test_std_zero_is_exact_mean(self):
        bt = BoardingTime(mean=1.2, std=0.0, min=0.3)
        assert all(bt.draw(z) == 1.2 for z in (-1e6, -3.0, 0.0, 2.5, 1e6))

    def test_huge_std_clamped(self):
        import random
        bt = BoardingTime(mean=1.0, std=1e6, min=0.3)
        rng = random.Random(0)
        draws = [bt.draw(rng.gauss(0, 1)) for _ in range(5000)]
        assert min(draws) >= 0.3 and draws.count(0.3) > 1000

    def test_simulator_draws(self):
        data = example_contract()
        data["building"]["elevators"][0]["boarding_time_s"] = {"mean": 1.2, "std": 0.0, "min": 0.3}
        data["building"]["elevators"][1]["boarding_time_s"] = {"mean": 1.0, "std": 500.0, "min": 0.3}
        cfg = make_cfg(data, simulation={"duration_sec": None})
        reqs = _example_requests(80)
        sim = Simulator(cfg, reqs)
        res = sim.run()
        ps = list(res.metrics.passengers.values())
        assert len(res.metrics.completed) == len(reqs)
        for p in ps:
            if p.elevator_name == "E1":
                assert p.boarding_s == 1.2
            else:
                assert p.boarding_s >= 0.3
        assert any(p.boarding_s == 0.3 for p in ps if p.elevator_name == "E2")


# ======================================================================
# 3. Extreme capacity & burst overload
# ======================================================================
def _burst_contract(n_cars=1, max_weight=1000, max_persons=13):
    data = small_contract(n_cars=0)
    data["building"]["floors"] = {"min": 0, "max": 10}
    data["building"]["elevators"] = [
        elevator_json(f"E{i + 1}", floors={"min": 0, "max": 10}, max_persons=max_persons,
                      max_weight_kg=max_weight, boarding_time_s={"mean": 1.2, "std": 0.3, "min": 0.3})
        for i in range(n_cars)]
    return data


def _limits_check(sim):
    for e in sim.building:
        assert len(e.riders) <= e.spec.max_persons, (e.name, len(e.riders))
        assert e.weight_load_kg() <= e.spec.max_weight_kg + 1e-9, (e.name, e.weight_load_kg())


def _assert_all_complete(res, n):
    rows = parse_output_csv(res.metrics.output_csv())
    by_req = check_output_consistency(rows)
    assert len(by_req) == n
    assert len(rows) == 3 * n
    assert res.summary["completed"] == n


class TestBurst:
    @pytest.mark.parametrize("algo", ALGOS)
    @pytest.mark.parametrize("n_cars", [1, 2])
    def test_25_simultaneous_calls(self, algo, n_cars):
        reqs = [CallRequest(f"R{i + 1}", 0.0, 0, 10) for i in range(25)]
        cfg = make_cfg(_burst_contract(n_cars), simulation={"algorithm": algo, "duration_sec": None})
        res = _run(cfg, reqs, _limits_check)
        _assert_all_complete(res, 25)
        assert res.summary["max_load_seen"] <= 13

    @pytest.mark.parametrize("algo", ALGOS)
    def test_weight_is_binding(self, algo):
        """300 kg rating: weight, not persons, limits the cabin."""
        reqs = [CallRequest(f"R{i + 1}", 0.0, 0, 10) for i in range(25)]
        cfg = make_cfg(_burst_contract(1, max_weight=300), simulation={"algorithm": algo, "duration_sec": None})
        res = _run(cfg, reqs, _limits_check)
        _assert_all_complete(res, 25)

    def test_rating_below_one_passenger(self):
        """A car rated below any body mass must still move everybody (one at a time)."""
        reqs = [CallRequest(f"R{i + 1}", 0.0, 0, 10) for i in range(5)]
        cfg = make_cfg(_burst_contract(1, max_weight=30), simulation={"duration_sec": None})
        res = _run(cfg, reqs, _limits_check)
        _assert_all_complete(res, 5)

    @pytest.mark.parametrize("algo", ALGOS)
    def test_example_mixed_burst(self, algo):
        reqs = [CallRequest(f"R{i + 1}", 0.0, 0, 10) for i in range(25)]
        reqs += [CallRequest(f"B{i + 1}", 0.0, -2, 20 - i % 5) for i in range(15)]
        reqs += [CallRequest(f"D{i + 1}", 0.0, 15, -1) for i in range(15)]
        cfg = make_cfg(example_contract(), simulation={"algorithm": algo, "duration_sec": None})
        res = _run(cfg, reqs, _limits_check)
        _assert_all_complete(res, len(reqs))

    def test_single_person_car(self):
        reqs = [CallRequest(f"R{i + 1}", 0.0, i % 3, 10 - i % 4) for i in range(10)]
        cfg = make_cfg(_burst_contract(1, max_persons=1), simulation={"duration_sec": None})
        res = _run(cfg, reqs, _limits_check)
        _assert_all_complete(res, 10)


# ======================================================================
# 4. Strict CSV invariants
# ======================================================================
def _assert_output_invariants(text, requests):
    lines = text.splitlines()
    assert lines[0] == ",".join(OUTPUT_HEADER) == "request_id,time_s,src,dst,elevator_id,event,floor"
    rows = parse_output_csv(text)
    by_req = check_output_consistency(rows)
    assert set(by_req) == {r.request_id for r in requests}
    req_by_id = {r.request_id: r for r in requests}
    for rid, ev in by_req.items():
        a, p, d = ev["ASSIGN"], ev["PICKUP"], ev["DROPOFF"]
        r = req_by_id[rid]
        assert a["time_s"] == pytest.approx(r.time_s, abs=0.005)
        assert a["time_s"] <= p["time_s"] < d["time_s"]
        assert a["floor"] == p["floor"] == r.src and d["floor"] == r.dst
    counts = {}
    for r in rows:
        counts[r["request_id"]] = counts.get(r["request_id"], 0) + 1
    assert set(counts.values()) == {3}


class TestCsvInvariants:
    def test_requests_header_and_order(self):
        rows = [{"request_id": f"R{i}", "time_s": t, "src": 0, "dst": 5}
                for i, t in [(3, 1.0), (1, 1.0), (2, 0.5), (10, 1.0), (4, 0.0)]]
        text = requests_csv(rows)
        assert text.splitlines()[0] == ",".join(REQUESTS_HEADER) == "request_id,time_s,src,dst"
        parsed = parse_requests_csv(text)
        keys = [(r["time_s"], r["request_id"]) for r in parsed]
        assert keys == sorted(keys)                   # literally (time_s, request_id)

    def test_generator_output_sorted(self, example):
        gen = RequestGenerator(example, count=300, rate_per_min=60.0)
        parsed = parse_requests_csv(requests_csv([r.to_contract() for r in gen.generate()]))
        keys = [(r["time_s"], r["request_id"]) for r in parsed]
        assert keys == sorted(keys) and len(parsed) == 300
        for r in parsed:
            example.check_request(r)

    @pytest.mark.parametrize("bad", [
        "request_id,time_s,src\nR1,0,0\n",
        "request_id,time,src,dst\nR1,0,0,1\n",
        "request_id,time_s,src,dst\nR1,1.0,0,1\nR2,0.5,0,2\n",
        "request_id,time_s,src,dst\nR1,0,0,1\nR1,1,0,2\n",
        "request_id,time_s,src,dst\nR1,abc,0,1\n",
        "request_id,time_s,src,dst\nR1,-1,0,1\n",
        "request_id,time_s,src,dst\nR1,0,0.5,1\n",
        "request_id,time_s,src,dst\nR1,0,0,1,9\n",
        "request_id,time_s,src,dst\nR1,nan,0,1\n",
        "",
    ])
    def test_bad_requests_csv(self, bad):
        with pytest.raises(ContractError):
            parse_requests_csv(bad)

    @pytest.mark.parametrize("algo", ALGOS)
    def test_output_invariants(self, example_cfg, algo):
        reqs = _example_requests(120, seed=5)
        cfg = example_cfg.with_overrides(simulation={"algorithm": algo, "duration_sec": None})
        res = _run(cfg, reqs)
        _assert_output_invariants(res.metrics.output_csv(), reqs)

    def test_output_rejects_missing_or_bad_rows(self):
        base = [
            {"request_id": "R1", "time_s": 1.0, "src": 0, "dst": 5, "elevator_id": "E1", "event": "ASSIGN", "floor": 0},
            {"request_id": "R1", "time_s": 2.0, "src": 0, "dst": 5, "elevator_id": "E1", "event": "PICKUP", "floor": 0},
            {"request_id": "R1", "time_s": 9.0, "src": 0, "dst": 5, "elevator_id": "E1", "event": "DROPOFF", "floor": 5},
        ]
        check_output_consistency(base)
        with pytest.raises(ContractError):
            check_output_consistency(base[:2])
        for i, key, value in [(1, "floor", 3), (2, "floor", 0), (1, "time_s", 0.5), (2, "time_s", 1.5),
                              (2, "elevator_id", "E2")]:
            rows = copy.deepcopy(base)
            rows[i][key] = value
            with pytest.raises(ContractError):
                check_output_consistency(rows)
        with pytest.raises(ContractError):
            parse_output_csv("request_id,time_s,src,dst,elevator_id,event,floor\nR1,1,0,5,E1,BOARD,0\n")


# ======================================================================
# 5. Determinism & standalone CLI decoupling
# ======================================================================
def _cli(*args, stdin=None, timeout=300):
    return subprocess.run([sys.executable, *args], cwd=ROOT, input=stdin, capture_output=True,
                          text=True, encoding="utf-8", timeout=timeout)


class TestDeterminismAndCli:
    def test_generator_and_simulator_byte_identical(self, tmp_path):
        outs = []
        for run in ("a", "b"):
            d = tmp_path / run
            d.mkdir()
            g = _cli("-m", "src.generator.request_generator", "--config", str(EXAMPLE_CONFIG),
                     "--output", str(d / "requests.csv"), "--count", "120", "--rate", "30")
            assert g.returncode == 0, g.stderr
            s = _cli("-m", "src.main", "--config", str(EXAMPLE_CONFIG), "--requests", str(d / "requests.csv"),
                     "--output", str(d / "output.csv"), "--summary", str(d / "summary.json"))
            assert s.returncode == 0, s.stderr
            outs.append(((d / "requests.csv").read_bytes(), (d / "output.csv").read_bytes()))
        assert outs[0] == outs[1]
        req_text = outs[0][0].decode("utf-8")
        reqs = [CallRequest.from_contract(r) for r in parse_requests_csv(req_text)]
        _assert_output_invariants(outs[0][1].decode("utf-8"), reqs)

    def test_different_seed_differs(self, tmp_path):
        texts = []
        for seed in (1, 2):
            p = tmp_path / f"r{seed}.csv"
            g = _cli("-m", "src.generator.request_generator", "--config", str(EXAMPLE_CONFIG),
                     "--output", str(p), "--count", "30", "--seed", str(seed))
            assert g.returncode == 0, g.stderr
            texts.append(p.read_bytes())
        assert texts[0] != texts[1]

    def test_external_matches_local(self, tmp_path):
        reqs = _example_requests(60, seed=3)
        base = make_cfg(example_contract(), simulation={"duration_sec": None})
        local = _run(base, reqs).metrics.output_csv()
        ext = _run(base.with_overrides(simulation={"allocation_mode": "EXTERNAL",
                                                   "allocator_cmd": "python -m src.algorithm"}), reqs)
        assert ext.metrics.output_csv() == local

    def test_allocator_cli_jsonl(self):
        config = json.loads(EXAMPLE_CONFIG.read_text(encoding="utf-8"))
        lines = [config,
                 {"elevator_id": "E1", "time_s": 0.0, "floor": 0, "queue": []},
                 {"elevator_id": "E2", "time_s": 0.0, "floor": 10, "queue": [], "persons": 0, "load_kg": 0.0},
                 {"request_id": "R1", "time_s": 1.0, "src": -2, "dst": 15},
                 {"request_id": "R2", "time_s": 2.0, "src": 0, "dst": 18},
                 {"elevator_id": "E1", "time_s": 3.0, "floor": -1, "queue": [-2, 15]},
                 {"request_id": "R3", "time_s": 3.5, "src": 5, "dst": 0},
                 {"request_id": "R4", "time_s": 4.0, "src": 12, "dst": 0}]
        p = _cli("-m", "src.algorithm", "--algorithm", "dd",
                 stdin="".join(json.dumps(m) + "\n" for m in lines), timeout=60)
        assert p.returncode == 0, p.stderr
        out = [json.loads(line) for line in p.stdout.splitlines()]
        assert [o["request_id"] for o in out] == ["R1", "R2", "R3", "R4"]
        cfg = SimulationConfig.from_dict(config)
        reqs = {m["request_id"]: m for m in lines if "src" in m}
        for o in out:
            assert schema_errors(o, "Response") == []
            cfg.check_response(reqs[o["request_id"]], o)
        assert out[0]["elevator_id"] == "E1" and out[2]["elevator_id"] == "E1"

    @pytest.mark.parametrize("bad", [
        {"request_id": "R1", "time_s": 1.0, "src": 0, "dst": 0},
        {"request_id": "R1", "time_s": 1.0, "src": 5, "dst": 50},
        {"request_id": "R1", "time_s": 1.0, "src": 0, "dst": 5, "x": 1},
        {"elevator_id": "E7", "time_s": 0.0, "floor": 0, "queue": []},
        [1, 2],
    ])
    def test_allocator_cli_rejects_invalid(self, bad):
        p = _cli("-m", "src.algorithm", "--config", str(EXAMPLE_CONFIG), stdin=json.dumps(bad) + "\n", timeout=60)
        assert p.returncode == 2 and p.stdout == "" and p.stderr

    def test_allocator_cli_requires_config_first(self):
        p = _cli("-m", "src.algorithm", stdin=json.dumps({"request_id": "R1", "time_s": 0, "src": 0, "dst": 3}) + "\n",
                 timeout=60)
        assert p.returncode == 2

    def test_allocator_in_process_jsonl(self, example):
        import io
        out = io.StringIO()
        msgs = [{"request_id": f"R{i}", "time_s": float(i), "src": -1, "dst": 20} for i in range(1, 30)]
        assert run_allocator_jsonl(io.StringIO("\n".join(json.dumps(m) for m in msgs)), out, "scan", example) == 0
        resp = [json.loads(x) for x in out.getvalue().splitlines()]
        assert len(resp) == 29 and all(r["elevator_id"] == "E1" for r in resp)
