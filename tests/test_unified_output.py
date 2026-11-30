"""Requirement #10: unified simulator output (requests + interleaved stop events)."""
import csv
import io

from src.core.metrics import UNIFIED_FIELDS
from src.simulator.engine import Simulator, compare_algorithms
from tests.conftest import reqs

REQS = [(1.0, 0, 5), (2.5, 3, 0), (4.0, 0, 8), (9.0, 7, 2), (12.0, 2, 9)]


def unified(cfg, rows=REQS):
    res = Simulator(cfg, reqs(*rows)).run()
    return res, list(csv.DictReader(io.StringIO(res.metrics.unified_csv())))


def test_header_and_row_counts(cfg):
    res, rows = unified(cfg)
    assert list(rows[0].keys()) == UNIFIED_FIELDS
    kinds = [r["event_type"] for r in rows]
    assert kinds.count("REQUEST") == len(REQS)
    assert kinds.count("STOP") == len(res.metrics.stop_events) == 2 * len(REQS)


def test_request_rows_reproduce_input_and_carry_allocation(cfg):
    res, rows = unified(cfg)
    req_rows = [r for r in rows if r["event_type"] == "REQUEST"]
    assert [(float(r["time"]), int(r["src"]), int(r["target"])) for r in req_rows] == REQS
    for r in req_rows:
        p = res.metrics.passengers[int(r["request_id"])]
        assert int(r["elevator_id"]) == p.elevator_id >= 0
        assert r["timestamp"] == r["time"] and r["floor"] == r["action"] == ""


def test_stop_rows_and_chronological_interleaving(cfg):
    _, rows = unified(cfg)
    stamps = [float(r["timestamp"]) for r in rows]
    assert stamps == sorted(stamps)
    stops = [r for r in rows if r["event_type"] == "STOP"]
    assert {r["action"] for r in stops} == {"PICKUP", "DROPOFF"}
    assert all(r["time"] == r["src"] == r["target"] == "" and r["floor"] != "" for r in stops)
    # each request appears before its own pickup, which appears before its drop-off
    for rid in range(len(REQS)):
        seq = [r["event_type"] + r["action"] for r in rows if int(r["request_id"]) == rid]
        assert seq == ["REQUEST", "STOPPICKUP", "STOPDROPOFF"]
    # the stream is really interleaved, not two blocks
    first_stop = next(i for i, r in enumerate(rows) if r["event_type"] == "STOP")
    last_req = max(i for i, r in enumerate(rows) if r["event_type"] == "REQUEST")
    assert first_stop < last_req


def test_write_outputs_keeps_legacy_files(cfg, tmp_path):
    out = cfg.output.__class__(requests_csv=str(tmp_path / "r.csv"), stop_log_csv=str(tmp_path / "log.csv"),
                               assignments_csv=str(tmp_path / "req.csv"), summary_json=str(tmp_path / "s.json"),
                               unified_csv=str(tmp_path / "unified.csv"))
    res = Simulator(cfg, reqs(*REQS)).run()
    paths = res.write_outputs(out)
    assert set(paths) == {"stop_log", "assignments", "summary", "unified"}
    assert all(p.exists() and p.stat().st_size > 0 for p in paths.values())
    assert (tmp_path / "unified.csv").read_text(encoding="utf-8") == res.metrics.unified_csv()


def test_default_config_points_to_unified_file(repo_root):
    from src.core.config import SimConfig
    assert SimConfig.load(repo_root / "data/sim_config.json").output.unified_csv == \
        "data/unified_simulation_output.csv"


def test_compare_algorithms_same_traffic(cfg):
    rq = reqs(*[(t, 0, 3 + t % 6) for t in range(0, 120, 4)])
    c = compare_algorithms(cfg, rq)
    assert [r["algorithm"] for r in c["results"]] == ["DD", "SCAN", "FCFS"]
    assert all(r["requests"] == len(rq) == r["completed"] for r in c["results"])
    assert set(c["dd_improvement_pct"]) == {"SCAN", "FCFS"}
    dd, fcfs = c["results"][0], c["results"][2]
    expected = round(100 * (fcfs["avg_total"] - dd["avg_total"]) / fcfs["avg_total"], 1)
    assert c["dd_improvement_pct"]["FCFS"]["avg_total"] == expected
