"""Request format and traffic generator tests."""
import pytest

from src.core.config import TRAFFIC_PROFILES
from src.core.models import CallRequest
from src.generator.request_generator import RequestGenerator, read_requests, write_requests


@pytest.mark.parametrize("profile", TRAFFIC_PROFILES)
def test_profiles_produce_valid_sorted_requests(cfg, profile):
    reqs = RequestGenerator(cfg, profile, seed=1, rate_per_min=20, duration_sec=900).generate()
    assert len(reqs) > 100
    times = [r.time for r in reqs]
    assert times == sorted(times) and times[-1] < 900
    for r in reqs:
        assert 0 <= r.src <= 9 and 0 <= r.target <= 9 and r.src != r.target
    assert [r.request_id for r in reqs] == list(range(len(reqs)))


def test_rate_is_respected(cfg):
    reqs = RequestGenerator(cfg, "uniform", seed=3, rate_per_min=30, duration_sec=3600).generate()
    assert 1600 < len(reqs) < 2000         # Poisson mean 1800


def test_up_peak_is_lobby_dominated(cfg):
    reqs = RequestGenerator(cfg, "up_peak", seed=2, rate_per_min=30, duration_sec=1800).generate()
    share = sum(r.src == 0 for r in reqs) / len(reqs)
    assert 0.8 < share < 0.95


def test_down_peak_is_lobby_bound(cfg):
    reqs = RequestGenerator(cfg, "down_peak", seed=2, rate_per_min=30, duration_sec=1800).generate()
    assert 0.8 < sum(r.target == 0 for r in reqs) / len(reqs) < 0.95


def test_lunch_mixes_lobby_and_interfloor(cfg):
    reqs = RequestGenerator(cfg, "lunch", seed=2, rate_per_min=30, duration_sec=1800).generate()
    lobby = sum(r.src == 0 or r.target == 0 for r in reqs) / len(reqs)
    assert 0.4 < lobby < 0.6


def test_seed_reproducibility(cfg):
    a = RequestGenerator(cfg, "lunch", seed=9).generate()
    b = RequestGenerator(cfg, "lunch", seed=9).generate()
    c = RequestGenerator(cfg, "lunch", seed=10).generate()
    assert a == b and a != c


@pytest.mark.parametrize("ext", ["csv", "json"])
def test_file_round_trip(tmp_path, cfg, ext):
    reqs = RequestGenerator(cfg, "uniform", seed=4, duration_sec=300).generate()
    path = write_requests(reqs, tmp_path / f"r.{ext}")
    assert read_requests(path) == reqs


def test_csv_missing_column(tmp_path):
    p = tmp_path / "bad.csv"
    p.write_text("time,src\n1,2\n")
    with pytest.raises(ValueError, match="target"):
        read_requests(p)


def test_invalid_request_rejected():
    with pytest.raises(ValueError):
        CallRequest(0, 1.0, 3, 3)
    with pytest.raises(ValueError):
        CallRequest(0, -1.0, 3, 4)
