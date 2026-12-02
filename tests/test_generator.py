"""Standalone request generator -> contract requests.csv (Section 11)."""
import subprocess
import sys

import pytest

from src.core.config import TRAFFIC_PROFILES, SimulationConfig
from src.core.contract import ContractError, REQUESTS_HEADER, parse_requests_csv, read_requests_csv
from src.core.models import CallRequest
from src.generator.request_generator import RequestGenerator, main, read_requests, write_requests
from tests.conftest import EXAMPLE_CONFIG, small_contract


@pytest.fixture
def small():
    return SimulationConfig.from_dict(small_contract())


@pytest.mark.parametrize("profile", TRAFFIC_PROFILES)
def test_profiles_produce_valid_sorted_requests(example, profile):
    reqs = RequestGenerator(example, profile, rate_per_min=20, duration_sec=900).generate()
    assert len(reqs) > 100
    times = [r.time_s for r in reqs]
    assert times == sorted(times) and len(set(times)) == len(times) and times[-1] < 900
    for r in reqs:
        example.check_request(r.to_contract())                # rule 6: src != dst, served
    assert [r.request_id for r in reqs] == [f"R{i}" for i in range(1, len(reqs) + 1)]


def test_express_only_pairs_are_never_generated():
    d = small_contract(n_cars=1)
    d["building"]["elevators"][0]["floors"] = [0, 5, 6, 7, 8, 9]
    cfg = SimulationConfig.from_dict(d)
    reqs = RequestGenerator(cfg, "uniform", count=300).generate()
    assert all(r.src in (0, 5, 6, 7, 8, 9) and r.dst in (0, 5, 6, 7, 8, 9) for r in reqs)


def test_count_and_rate(small):
    assert len(RequestGenerator(small, "uniform", count=37).generate()) == 37
    reqs = RequestGenerator(small, "uniform", rate_per_min=30, duration_sec=3600).generate()
    assert 1600 < len(reqs) < 2000                          # Poisson mean 1800


def test_metadata_hints_are_used(example):
    gen = RequestGenerator(example)
    assert gen.profile == "up_peak" and gen.rate_per_min == 9.0 and gen.lobby == 0 and gen.seed == 42
    reqs = RequestGenerator(example, "up_peak", rate_per_min=30, duration_sec=1800).generate()
    assert 0.8 < sum(r.src == 0 for r in reqs) / len(reqs) < 0.95


def test_lobby_hint_moves_the_traffic():
    d = small_contract()
    d["building"]["metadata"]["lobby_floor"] = 4
    reqs = RequestGenerator(SimulationConfig.from_dict(d), "down_peak", rate_per_min=30).generate()
    assert 0.8 < sum(r.dst == 4 for r in reqs) / len(reqs) < 0.95


def test_lunch_mixes_lobby_and_interfloor(small):
    reqs = RequestGenerator(small, "lunch", rate_per_min=30, duration_sec=1800).generate()
    assert 0.4 < sum(r.src == 0 or r.dst == 0 for r in reqs) / len(reqs) < 0.6


def test_seed_reproducibility(small):
    a = RequestGenerator(small, "lunch").generate()
    assert a == RequestGenerator(small, "lunch").generate()                 # config seed
    assert a != RequestGenerator(small.with_seed(8), "lunch").generate()
    assert RequestGenerator(small, "lunch", seed=8).generate() == RequestGenerator(small.with_seed(8), "lunch").generate()


def test_csv_round_trip_and_exact_format(tmp_path, example):
    reqs = RequestGenerator(example, "uniform", count=50).generate()
    path = write_requests(reqs, tmp_path / "requests.csv")
    raw = path.read_bytes()
    assert raw.decode("utf-8").splitlines()[0] == ",".join(REQUESTS_HEADER) == "request_id,time_s,src,dst"
    assert b"\r\n" not in raw
    assert read_requests(path, example) == reqs


@pytest.mark.parametrize("text,msg", [
    ("time,src,target\n1,2,3\n", "header must be exactly"),
    ("request_id,time_s,src,dst\nR1,1.0,0\n", "expected 4 columns"),
    ("request_id,time_s,src,dst\nR1,abc,0,3\n", "time_s"),
    ("request_id,time_s,src,dst\nR1,1.0,0.5,3\n", "src"),
    ("request_id,time_s,src,dst\nR1,-1,0,3\n", "minimum"),
    ("request_id,time_s,src,dst\nR1,5,0,3\nR2,4,0,3\n", "sorted"),
    ("request_id,time_s,src,dst\nR1,5,0,3\nR1,6,0,3\n", "duplicate"),
    ("", "empty"),
])
def test_malformed_csv_rejected(text, msg):
    with pytest.raises(ContractError, match=msg):
        parse_requests_csv(text)


def test_csv_ties_and_bom_accepted():
    rows = parse_requests_csv("﻿request_id,time_s,src,dst\nR10,1.00,0,3\nR2,1.00,0,4\n")
    assert [r["request_id"] for r in rows] == ["R10", "R2"]


def test_rule6_enforced_when_reading_with_a_config(tmp_path, example):
    p = tmp_path / "r.csv"
    p.write_text("request_id,time_s,src,dst\nR1,1.0,0,5\nR2,2.0,3,3\n", encoding="utf-8")
    assert len(read_requests_csv(p)) == 2                  # schema-valid rows ...
    with pytest.raises(ContractError, match="src == dst"):  # ... but rule 6 fails
        read_requests(p, example)


def test_invalid_request_object_rejected():
    with pytest.raises(ValueError):
        CallRequest("R1", 1.0, 3, 3)
    with pytest.raises(ValueError):
        CallRequest("R1", -1.0, 3, 4)


def test_cli(tmp_path, repo_root, capsys):
    out = tmp_path / "requests.csv"
    assert main(["--config", str(EXAMPLE_CONFIG), "--output", str(out), "--count", "25", "--profile", "lunch"]) == 0
    assert len(read_requests_csv(out)) == 25
    bad = tmp_path / "bad.json"
    bad.write_text('{"seed": 1}', encoding="utf-8")
    assert main(["--config", str(bad), "--output", str(out)]) == 2
    assert "building" in capsys.readouterr().err
    r = subprocess.run([sys.executable, "-m", "src.generator.request_generator", "--config", str(EXAMPLE_CONFIG),
                        "--output", str(tmp_path / "r2.csv"), "--duration", "120"],
                       cwd=repo_root, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert read_requests_csv(tmp_path / "r2.csv")
