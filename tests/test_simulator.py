"""Simulator integration: physics + contract allocation + output.csv."""
import pytest

from src.core.config import ALGORITHMS
from src.core.contract import ContractError, check_output_consistency, parse_output_csv
from src.generator.request_generator import RequestGenerator
from src.simulator.engine import Simulator, compare_algorithms
from tests.conftest import example_contract, make_cfg, reqs


def simulate(cfg, requests, algo="DD"):
    sim = Simulator(cfg.with_overrides(simulation={"algorithm": algo}), requests)
    return sim, sim.run()


@pytest.mark.parametrize("algo", ALGORITHMS)
def test_every_request_is_served_exactly_once(cfg, algo):
    requests = RequestGenerator(cfg.contract, "uniform", rate_per_min=8, duration_sec=600).generate()
    _, res = simulate(cfg, requests, algo)
    assert res.summary["completed"] == len(requests)
    rows = parse_output_csv(res.metrics.output_csv())
    assert len(rows) == 3 * len(requests)
    by_req = check_output_consistency(rows)
    assert set(by_req) == {r.request_id for r in requests}
    assert res.building.is_quiescent()


@pytest.mark.parametrize("algo", ALGORITHMS)
def test_example_config_with_basement_and_express_car(example_cfg, algo):
    requests = RequestGenerator(example_cfg.contract, "lunch", rate_per_min=10, duration_sec=600).generate()
    assert any(r.src < 0 or r.dst < 0 for r in requests)
    _, res = simulate(example_cfg, requests, algo)
    by_req = check_output_consistency(parse_output_csv(res.metrics.output_csv()))
    assert len(by_req) == len(requests) == res.summary["completed"]
    e2 = example_cfg.contract.elevator("E2")
    for rid, ev in by_req.items():
        if ev["ASSIGN"]["elevator_id"] == "E2":
            assert e2.serves(ev["ASSIGN"]["src"], ev["ASSIGN"]["dst"])     # rule 8 end to end
    assert {ev["ASSIGN"]["elevator_id"] for ev in by_req.values()} == {"E1", "E2"}


def test_output_rows_match_section12_semantics(cfg):
    # all cars idle at 0; R1 at t=1 from 4 to 7: 4 floors (5 s) -> doors open at 1+5+2 = 8 (PICKUP);
    # board 1 + close 2 -> 11; 3 floors (4 s) -> 15; doors open at 17 (DROPOFF)
    _, res = simulate(cfg, reqs((1.0, 4, 7)))
    text = res.metrics.output_csv()
    assert text.splitlines() == [
        "request_id,time_s,src,dst,elevator_id,event,floor",
        "R1,1.00,4,7,E1,ASSIGN,4",
        "R1,8.00,4,7,E1,PICKUP,4",
        "R1,17.00,4,7,E1,DROPOFF,7",
    ]
    p = res.metrics.passengers["R1"]
    assert p.predicted_arrival == pytest.approx(p.dropoff_time, abs=1e-6)


def test_output_is_chronological(cfg):
    requests = RequestGenerator(cfg.contract, "lunch", rate_per_min=12, duration_sec=300).generate()
    rows = parse_output_csv(simulate(cfg, requests)[1].metrics.output_csv())
    order = {"ASSIGN": 0, "PICKUP": 1, "DROPOFF": 2}
    keys = [(r["time_s"], order[r["event"]]) for r in rows]
    assert keys == sorted(keys)


def test_calls_are_dispatched_at_their_exact_time(cfg):
    a = simulate(cfg, reqs((1.013, 4, 7)))[1].metrics.passengers["R1"]
    coarse = cfg.with_overrides(simulation={"time_step_sec": 0.5})
    b = simulate(coarse, reqs((1.013, 4, 7)))[1].metrics.passengers["R1"]
    assert a.assign_time == b.assign_time == 1.013
    assert a.dropoff_time == pytest.approx(b.dropoff_time, abs=1e-9) == pytest.approx(17.013)


def test_seeded_boarding_times_are_reproducible():
    contract = example_contract()
    cfg = make_cfg(contract)
    requests = RequestGenerator(cfg.contract, "up_peak", rate_per_min=12, duration_sec=300).generate()
    run1 = simulate(cfg, requests)[1].metrics
    run2 = simulate(cfg, requests)[1].metrics
    assert run1.output_csv() == run2.output_csv()
    b1 = [p.boarding_s for p in run1.passengers.values()]
    assert len(set(b1)) > len(b1) // 2                                     # really random ...
    assert all(x >= 0.3 for x in b1)                                       # ... clamped at min
    other = simulate(cfg.with_overrides(seed=43), requests)[1].metrics
    assert [p.boarding_s for p in other.passengers.values()] != b1


def test_boarding_draws_do_not_depend_on_the_algorithm(example_cfg):
    requests = RequestGenerator(example_cfg.contract, "uniform", count=60).generate()
    z = {}
    for algo in ALGORITHMS:
        ps = simulate(example_cfg, requests, algo)[1].metrics.passengers.values()
        z[algo] = {p.rid: (p.boarding_s, p.elevator_name) for p in ps}
    # same car -> same boarding time, whichever algorithm chose it
    for rid, (b, car) in z["DD"].items():
        for algo in ("SCAN", "FCFS"):
            if z[algo][rid][1] == car:
                assert z[algo][rid][0] == b


def test_capacity_never_exceeded_under_heavy_up_peak(cfg):
    requests = RequestGenerator(cfg.contract, "up_peak", rate_per_min=40, duration_sec=300).generate()
    _, res = simulate(cfg, requests)
    assert res.summary["completed"] == len(requests)
    assert res.summary["max_load_seen"] <= 8


def test_simultaneous_calls(cfg):
    _, res = simulate(cfg, reqs(*[(10.0, 0, 9 - (i % 5)) for i in range(20)]))
    assert res.summary["completed"] == 20


def test_requests_violating_rule6_rejected(cfg, example_cfg):
    with pytest.raises(ContractError):
        Simulator(cfg, reqs((0, 0, 42)))
    with pytest.raises(ContractError, match="no elevator"):
        d = example_contract()
        d["building"]["elevators"] = d["building"]["elevators"][1:]       # express car only
        Simulator(make_cfg(d), reqs((0, 0, 5)))
    with pytest.raises(ValueError, match="duplicate"):
        Simulator(cfg, reqs((0, 0, 3)) + reqs((1, 0, 4)))


def test_online_no_future_knowledge(cfg):
    sim = Simulator(cfg, reqs((50.0, 3, 6)))
    while sim.now < 49.9:
        sim.step()
    assert not sim.metrics.passengers
    sim.run()
    assert sim.metrics.passengers["R1"].assign_time == 50.0


def test_inject_manual_call(cfg):
    sim = Simulator(cfg, [])
    for _ in range(20):
        sim.step()
    r = sim.inject(2, 8)
    assert r.request_id == "M1"
    sim.run()
    assert sim.metrics.passengers["M1"].dropoff_time is not None


def test_dd_beats_baselines_on_total_time(cfg):
    """Regression guard for the core claim, through the contract interface."""
    for profile in ("up_peak", "lunch"):
        requests = RequestGenerator(cfg.contract, profile, seed=21, rate_per_min=12, duration_sec=900).generate()
        totals = {a: simulate(cfg, requests, a)[1].summary["avg_total"] for a in ALGORITHMS}
        assert totals["DD"] < totals["SCAN"] < totals["FCFS"], (profile, totals)


def test_compare_algorithms_same_traffic(cfg):
    rq = reqs(*[(t, 0, 3 + t % 6) for t in range(0, 120, 4)])
    c = compare_algorithms(cfg, rq)
    assert [r["algorithm"] for r in c["results"]] == ["DD", "SCAN", "FCFS"]
    assert all(r["requests"] == len(rq) == r["completed"] for r in c["results"])
    dd, fcfs = c["results"][0], c["results"][2]
    expected = round(100 * (fcfs["avg_total"] - dd["avg_total"]) / fcfs["avg_total"], 1)
    assert c["dd_improvement_pct"]["FCFS"]["avg_total"] == expected


def test_write_outputs(cfg, tmp_path):
    out = cfg.output.__class__(output_csv=str(tmp_path / "output.csv"), summary_json=str(tmp_path / "s.json"))
    res = Simulator(cfg, reqs((1, 0, 5), (2, 3, 0))).run()
    paths = res.write_outputs(out)
    assert paths["output"].read_text(encoding="utf-8") == res.metrics.output_csv()
    assert paths["summary"].stat().st_size > 0
