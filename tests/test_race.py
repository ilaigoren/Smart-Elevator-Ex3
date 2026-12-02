"""Lock-step three-way race (FCFS vs SCAN vs DD) used by the 3D view."""
from src.simulator.engine import Simulator
from src.simulator.race import RACE_ORDER, run_race
from tests.conftest import reqs

CALLS = [(1.0, 0, 5), (2.0, 0, 5), (3.0, 0, 8), (4.0, 6, 0), (8.0, 0, 9), (9.0, 2, 7)]


def test_race_matches_independent_runs(cfg):
    rq = reqs(*CALLS)
    race = run_race(cfg, rq, duration_sec=60)
    assert race["algorithms"] == list(RACE_ORDER)
    for algo, summary in zip(RACE_ORDER, race["summary"]):
        solo = Simulator(cfg.with_overrides(simulation={"algorithm": algo, "duration_sec": 60}), rq).run().summary
        assert summary["avg_total"] == solo["avg_total"] and summary["total_stops"] == solo["total_stops"]


def test_race_frames_track_kpis(cfg):
    race = run_race(cfg, reqs(*CALLS), frame_dt=1.0, duration_sec=30)
    delivered = [[f["s"][i]["k"][0] for f in race["frames"]] for i in range(3)]
    for series in delivered:
        assert series == sorted(series) and series[-1] == len(CALLS)     # monotone, ends complete
    for i, algo in enumerate(RACE_ORDER):
        assert race["frames"][-1]["s"][i]["k"][3] == race["summary"][i]["avg_total"].__round__(2)
        assert race["finish_time"][algo] >= 30


def test_race_on_example_config_has_basement_and_express_car(example_cfg):
    from src.generator.request_generator import RequestGenerator
    rq = RequestGenerator(example_cfg.contract, "lunch", rate_per_min=12, duration_sec=60).generate()
    race = run_race(example_cfg, rq, duration_sec=60)
    assert race["floors"] == [-2, 20] and race["lobby"] == 0
    assert race["car_names"] == ["E1", "E2"] and race["capacities"] == [13, 20]
    assert 5 not in race["car_floors"][1] and -2 in race["car_floors"][0]
    assert all(s["k"][0] == len(rq) for s in race["frames"][-1]["s"])


def test_finish_order_dd_beats_fcfs_on_shared_lobby_traffic(cfg):
    rq = reqs(*[(t * 0.5, 0, 9 if t % 2 else 5) for t in range(16)])
    race = run_race(cfg, rq, duration_sec=10)
    assert race["finish_time"]["DD"] < race["finish_time"]["FCFS"]
