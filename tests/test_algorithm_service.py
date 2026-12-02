"""Standalone allocation algorithm: contract messages in, contract Responses out."""
import io
import json
import subprocess
import sys

import pytest

from src.algorithm import AllocatorService
from src.algorithm.__main__ import run
from src.core.contract import ContractError, validate
from tests.conftest import EXAMPLE_CONFIG, example_contract


def state(eid, floor, queue=(), t=0.0, **extra):
    return {"elevator_id": eid, "time_s": t, "floor": floor, "queue": list(queue), **extra}


def test_has_no_dependency_on_simulator_or_generator(repo_root):
    code = ("import sys; import src.algorithm, src.algorithm.__main__; "
            "bad = [m for m in sys.modules if m.startswith(('src.simulator', 'src.generator', 'src.gui'))]; "
            "print(bad); sys.exit(1 if bad else 0)")
    r = subprocess.run([sys.executable, "-c", code], cwd=repo_root, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.parametrize("algo", ["dd", "scan", "fcfs"])
def test_every_response_is_contract_valid_on_example_config(algo):
    svc = AllocatorService(example_contract(), algo)
    floors = list(range(-2, 21))
    n = 0
    for src in floors:
        for dst in floors:
            if src == dst:
                continue
            n += 1
            r = {"request_id": f"R{n}", "time_s": float(n), "src": src, "dst": dst}
            resp = svc.on_request(r)
            validate(resp, "Response")
            assert resp["request_id"] == r["request_id"]
            if not (src in (0, *range(10, 21)) and dst in (0, *range(10, 21))):
                assert resp["elevator_id"] == "E1"            # express E2 cannot serve it (rule 8)


def test_initial_model_comes_from_the_config():
    svc = AllocatorService(example_contract())
    assert [(c.spec.id, c.floor) for c in svc.cars] == [("E1", 0), ("E2", 10)]
    # E2 waits at 10: a 10 -> 20 trip goes to the express car
    assert svc.on_request({"request_id": "R1", "time_s": 0, "src": 10, "dst": 20})["elevator_id"] == "E2"


def test_states_correct_the_internal_model():
    svc = AllocatorService(example_contract(), "dd")
    svc.on_request({"request_id": "R1", "time_s": 0.0, "src": 0, "dst": 7})
    e1 = svc.cars[0]
    assert e1.waiting == [("R1", 0, 7)]
    svc.on_state(state("E1", 0, [7], t=3.0, persons=1))           # floor 0 left the queue: boarded
    assert e1.waiting == [] and e1.riders == [("R1", 7)] and e1.direction() == 1
    svc.on_state(state("E1", 7, [], t=20.0))                       # 7 left the queue: arrived
    assert e1.riders == [] and e1.floor == 7
    with pytest.raises(ContractError):
        svc.on_state(state("E9", 0))
    with pytest.raises(ContractError):
        svc.on_state(state("E1", 0, extra_field=1))


def test_requests_violating_rule6_are_rejected():
    svc = AllocatorService(example_contract())
    with pytest.raises(ContractError, match="src == dst"):
        svc.on_request({"request_id": "R1", "time_s": 0, "src": 3, "dst": 3})
    with pytest.raises(ContractError, match="no elevator"):
        svc.on_request({"request_id": "R2", "time_s": 0, "src": 3, "dst": 99})
    svc.on_request({"request_id": "R3", "time_s": 0, "src": 0, "dst": 3})
    with pytest.raises(ContractError, match="duplicate"):
        svc.on_request({"request_id": "R3", "time_s": 1, "src": 0, "dst": 4})


def test_stalled_car_is_avoided():
    svc = AllocatorService(example_contract(), "dd")
    e1 = svc.cars[0]
    for t in (0.0, 30.0, 70.0):                                    # same floor + same queue for 70 s
        svc.on_state(state("E1", 0, [5], t=t))
    assert e1.stalled(70.0)
    svc.cars[0].waiting.append(("X", 0, 5))
    resp = svc.on_request({"request_id": "R1", "time_s": 70.0, "src": 0, "dst": 12})
    assert resp["elevator_id"] == "E2"                             # E1 would be the natural choice
    svc.on_state(state("E1", 1, [5], t=71.0))                      # moving again
    assert not e1.stalled(71.0)


def test_jsonl_runner_with_config_as_first_line():
    lines = [json.dumps(example_contract()),
             json.dumps(state("E1", 0)), json.dumps(state("E2", 10)),
             json.dumps({"request_id": "R1", "time_s": 3.1, "src": 0, "dst": 7}),
             "",
             json.dumps({"request_id": "R2", "time_s": 4.0, "src": 10, "dst": 20})]
    out = io.StringIO()
    assert run(io.StringIO("\n".join(lines) + "\n"), out, "dd") == 0
    responses = [json.loads(x) for x in out.getvalue().splitlines()]
    assert responses == [{"request_id": "R1", "elevator_id": "E1"}, {"request_id": "R2", "elevator_id": "E2"}]


def test_jsonl_runner_rejects_invalid_messages(capsys):
    bad = json.dumps({"request_id": "R1", "time_s": 1, "src": 0, "dst": 7, "priority": 1})
    assert run(io.StringIO(json.dumps(example_contract()) + "\n" + bad + "\n"), io.StringIO()) == 2
    assert "line 2" in capsys.readouterr().err
    assert run(io.StringIO('{"request_id": "R1", "time_s": 1, "src": 0, "dst": 7}\n'), io.StringIO()) == 2


def test_cli_process(repo_root):
    msgs = "\n".join(json.dumps(m) for m in (
        state("E1", 0), {"request_id": "R1", "time_s": 1.0, "src": -2, "dst": 15})) + "\n"
    r = subprocess.run([sys.executable, "-m", "src.algorithm", "--config", str(EXAMPLE_CONFIG),
                        "--algorithm", "scan"], input=msgs, cwd=repo_root, capture_output=True, text=True,
                       timeout=60)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == {"request_id": "R1", "elevator_id": "E1"}
