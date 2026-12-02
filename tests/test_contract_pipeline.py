"""The three modules run independently and talk only through contract files /
messages: generator -> requests.csv -> simulator <-> algorithm -> output.csv.

Everything runs on the contract's own ``example.config.json`` (basement
floors -2/-1 and the express elevator E2)."""
import json
import subprocess
import sys

import pytest

from src.core.contract import (OUTPUT_HEADER, REQUESTS_HEADER, ContractError, check_output_consistency,
                               natural_key, parse_output_csv, read_output_csv, read_requests_csv)
from src.main import main as simulator_main
from tests.conftest import EXAMPLE_CONFIG


def cli(repo_root, *args, input=None):
    return subprocess.run([sys.executable, *args], cwd=repo_root, capture_output=True, text=True,
                          input=input, timeout=300)


@pytest.fixture(scope="module")
def requests_csv(tmp_path_factory):
    root = __import__("pathlib").Path(__file__).resolve().parents[1]
    path = tmp_path_factory.mktemp("pipeline") / "requests.csv"
    r = cli(root, "-m", "src.generator.request_generator", "--config", str(EXAMPLE_CONFIG),
            "--output", str(path), "--profile", "lunch", "--count", "150", "--rate", "12")
    assert r.returncode == 0, r.stderr
    return path


def test_requests_csv_exact_format(requests_csv, example):
    text = requests_csv.read_text(encoding="utf-8")
    assert text.splitlines()[0] == "request_id,time_s,src,dst"
    rows = read_requests_csv(requests_csv)
    assert len(rows) == 150 and tuple(rows[0]) == REQUESTS_HEADER
    keys = [(r["time_s"], natural_key(r["request_id"])) for r in rows]
    assert keys == sorted(keys)
    assert any(r["src"] < 0 or r["dst"] < 0 for r in rows)                  # basement traffic
    for r in rows:
        example.check_request(r)


@pytest.mark.parametrize("algorithm", ["dd", "scan", "fcfs"])
def test_simulator_cli_writes_contract_output(repo_root, requests_csv, tmp_path, algorithm):
    out = tmp_path / f"output_{algorithm}.csv"
    r = cli(repo_root, "-m", "src.main", "--config", str(EXAMPLE_CONFIG), "--requests", str(requests_csv),
            "--algorithm", algorithm, "--output", str(out), "--summary", str(tmp_path / "s.json"))
    assert r.returncode == 0, r.stderr
    text = out.read_text(encoding="utf-8")
    assert text.splitlines()[0] == ",".join(OUTPUT_HEADER) == "request_id,time_s,src,dst,elevator_id,event,floor"
    rows = read_output_csv(out)
    reqs = {q["request_id"]: q for q in read_requests_csv(requests_csv)}
    assert len(rows) == 3 * len(reqs)
    by_req = check_output_consistency(rows)
    assert set(by_req) == set(reqs)
    for rid, ev in by_req.items():
        q = reqs[rid]
        assert ev["ASSIGN"]["time_s"] == q["time_s"]                         # ASSIGN = request time
        assert (ev["ASSIGN"]["src"], ev["ASSIGN"]["dst"]) == (q["src"], q["dst"])
    if algorithm == "dd":
        assert {ev["ASSIGN"]["elevator_id"] for ev in by_req.values()} == {"E1", "E2"}


def test_standalone_algorithm_process_gives_identical_output(repo_root, requests_csv, tmp_path):
    """--algorithm external drives `python -m src.algorithm` purely through
    JSON Lines contract messages; the result equals the in-process run."""
    local, ext = tmp_path / "local.csv", tmp_path / "ext.csv"
    for algo, path, extra in (("dd", local, []),
                              ("external", ext, ["--allocator-cmd", "python -m src.algorithm --algorithm dd"])):
        assert simulator_main(["--config", str(EXAMPLE_CONFIG), "--requests", str(requests_csv),
                               "--algorithm", algo, "--output", str(path),
                               "--summary", str(tmp_path / "s.json"), *extra]) == 0
    assert ext.read_bytes() == local.read_bytes()


def test_algorithm_answers_simulator_style_message_stream(repo_root, requests_csv, example):
    """Feed the standalone algorithm states + requests exactly as a simulator would."""
    rows = read_requests_csv(requests_csv)[:20]
    lines = []
    for q in rows:
        for e in example.elevators:
            lines.append({"elevator_id": e.id, "time_s": q["time_s"], "floor": e.initial_floor, "queue": []})
        lines.append(q)
    r = cli(repo_root, "-m", "src.algorithm", "--config", str(EXAMPLE_CONFIG),
            input="\n".join(json.dumps(m) for m in lines) + "\n")
    assert r.returncode == 0, r.stderr
    responses = [json.loads(x) for x in r.stdout.splitlines()]
    assert [x["request_id"] for x in responses] == [q["request_id"] for q in rows]
    for q, resp in zip(rows, responses):
        example.check_response(q, resp)


def test_simulator_rejects_foreign_files(repo_root, tmp_path, capsys):
    bad_req = tmp_path / "requests.csv"
    bad_req.write_text("time,src,target\n1,0,5\n", encoding="utf-8")
    assert simulator_main(["--config", str(EXAMPLE_CONFIG), "--requests", str(bad_req),
                           "--output", str(tmp_path / "o.csv")]) == 2
    assert "header must be exactly" in capsys.readouterr().err
    unserved = tmp_path / "unserved.csv"
    unserved.write_text("request_id,time_s,src,dst\nR1,1.0,0,21\n", encoding="utf-8")
    assert simulator_main(["--config", str(EXAMPLE_CONFIG), "--requests", str(unserved),
                           "--output", str(tmp_path / "o.csv")]) == 2
    bad_cfg = tmp_path / "cfg.json"
    cfg = json.loads(EXAMPLE_CONFIG.read_text(encoding="utf-8"))
    cfg["building"]["elevators"][0]["speed"] = 2
    bad_cfg.write_text(json.dumps(cfg), encoding="utf-8")
    assert simulator_main(["--config", str(bad_cfg), "--requests", str(unserved)]) == 2
    assert "Additional properties" in capsys.readouterr().err


def test_external_allocator_that_breaks_rule8_is_caught(repo_root, tmp_path):
    rogue = tmp_path / "rogue.py"
    rogue.write_text("import sys, json\n"
                     "for line in sys.stdin:\n"
                     "    m = json.loads(line)\n"
                     "    if 'request_id' in m and 'src' in m:\n"
                     "        print(json.dumps({'request_id': m['request_id'], 'elevator_id': 'E2'}), flush=True)\n",
                     encoding="utf-8")
    reqs = tmp_path / "r.csv"
    reqs.write_text("request_id,time_s,src,dst\nR1,1.0,0,5\n", encoding="utf-8")
    from src.core.config import SimConfig
    from src.generator.request_generator import read_requests
    from src.simulator.engine import Simulator
    c = SimConfig.load(EXAMPLE_CONFIG, simulation={"allocation_mode": "EXTERNAL", "duration_sec": None,
                                                    "allocator_cmd": f'"{sys.executable}" "{rogue}"'})
    sim = Simulator(c, read_requests(reqs))
    try:
        with pytest.raises(ContractError, match="E2 does not stop"):
            sim.run()
    finally:
        sim.close()


def test_output_consistency_checker_catches_errors():
    good = [
        {"request_id": "R1", "time_s": 1.0, "src": 0, "dst": 7, "elevator_id": "E1", "event": "ASSIGN", "floor": 0},
        {"request_id": "R1", "time_s": 2.0, "src": 0, "dst": 7, "elevator_id": "E1", "event": "PICKUP", "floor": 0},
        {"request_id": "R1", "time_s": 9.0, "src": 0, "dst": 7, "elevator_id": "E1", "event": "DROPOFF", "floor": 7},
    ]
    check_output_consistency(good)
    for i, patch in ((1, {"elevator_id": "E2"}), (2, {"floor": 0}), (1, {"time_s": 0.5})):
        bad = [dict(r) for r in good]
        bad[i].update(patch)
        with pytest.raises(ContractError):
            check_output_consistency(bad)
    with pytest.raises(ContractError, match="expected rows"):
        check_output_consistency(good[:2])
    with pytest.raises(ContractError, match="header"):
        parse_output_csv("request_id,time_s,src,dst,elevator_id,action,floor\n")
