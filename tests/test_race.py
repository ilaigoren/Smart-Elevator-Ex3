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


def _lobby_heavy_race(example_cfg):
    from src.generator.request_generator import RequestGenerator
    rq = RequestGenerator(example_cfg.contract, "up_peak", rate_per_min=20, duration_sec=120).generate()
    rq += reqs(*[(1.0 + i * 0.3, -2, 15) for i in range(3)])            # basement trips too
    rq = [r.__class__(f"Q{i}", r.time_s, r.src, r.dst) for i, r in enumerate(sorted(rq, key=lambda r: r.time_s))]
    return rq, run_race(example_cfg, rq, frame_dt=0.5, duration_sec=120)


def test_frames_carry_every_pickup_and_dropoff_exactly_once(example_cfg):
    """The 3D view animates boarding from these events, so each request must
    produce one PICKUP at its src and one DROPOFF at its dst, per algorithm."""
    rq, race = _lobby_heavy_race(example_cfg)
    pairs = sorted((r.src, r.dst) for r in rq)
    for si in range(len(race["algorithms"])):
        ev = [e for f in race["frames"] for e in f["s"][si]["e"]]
        boards = sorted((e[2], e[3]) for e in ev if e[0] == 0)
        drops = sorted((e[2], e[3]) for e in ev if e[0] == 1)
        assert boards == pairs
        assert all(floor == dst for floor, dst in drops) and len(drops) == len(rq)
        assert sum(1 for e in ev if e[0] == 0 and e[2] == 0) > 10       # lobby pickups happen


def test_every_waiting_passenger_who_leaves_the_queue_boards_a_car(example_cfg):
    """Frame-to-frame consistency: a waiter that disappears from ``w`` has a
    PICKUP event (same car, floor and destination), the car is at that floor
    with its doors open, and the passenger is on board in the new frame."""
    from collections import Counter
    _, race = _lobby_heavy_race(example_cfg)
    fr = race["frames"]
    for si in range(len(race["algorithms"])):
        for a, b in zip(fr, fr[1:]):
            A, B = a["s"][si], b["s"][si]
            gone = Counter(map(tuple, A["w"])) - Counter(map(tuple, B["w"]))
            picked = Counter((e[2], e[3], e[1]) for e in B["e"] if e[0] == 0)
            assert not (gone - picked), (b["t"], gone, picked)          # nobody vanishes without boarding
            for kind, car, floor, dst, t in B["e"]:
                assert a["t"] - 1e-6 <= t <= b["t"] + 1e-6
                if kind == 0:
                    pos, door, _, riders = B["c"][car]
                    assert abs(pos - floor) < 1e-6 and door > 0 and dst in riders


def test_finish_order_dd_beats_fcfs_on_shared_lobby_traffic(cfg):
    rq = reqs(*[(t * 0.5, 0, 9 if t % 2 else 5) for t in range(16)])
    race = run_race(cfg, rq, duration_sec=10)
    assert race["finish_time"]["DD"] < race["finish_time"]["FCFS"]
