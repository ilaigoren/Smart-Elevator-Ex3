"""Smoke tests for the web dashboard API (server bound to an ephemeral port)."""
import json
import threading
import time
import urllib.request

import pytest

from src.core.contract import check_output_consistency, parse_output_csv
from src.gui.dashboard import serve


@pytest.fixture
def dashboard(cfg):
    srv, session = serve(cfg, port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", session
    session.stop()
    srv.shutdown()


def get(url):
    with urllib.request.urlopen(url, timeout=5) as r:
        return r.status, r.read()


def post(url, body):
    req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read())


def test_index_served(dashboard):
    status, body = get(dashboard[0] + "/")
    assert status == 200 and b"<canvas" in body


def test_state_shape(dashboard):
    s = json.loads(get(dashboard[0] + "/api/state")[1])
    assert {"time", "algorithm", "elevators", "metrics", "waiting", "session", "events"} <= set(s)
    assert len(s["elevators"]) == 3
    assert {"pos", "dir", "load", "stops", "phase", "door"} <= set(s["elevators"][0])


def test_controls_and_manual_call(dashboard):
    url, session = dashboard
    s = post(url + "/api/control", {"action": "reset", "algorithm": "SCAN", "traffic": False})
    assert s["algorithm"] == "SCAN" and s["session"]["traffic"] is False
    r = post(url + "/api/call", {"src": 0, "dst": 6})
    assert r["request_id"] == "M1"
    assert post(url + "/api/call", {"src": 0, "target": 5})["request_id"] == "M2"   # legacy key
    post(url + "/api/control", {"action": "start", "speed": 100})
    deadline = time.time() + 10
    while time.time() < deadline:
        s = json.loads(get(url + "/api/state")[1])
        if s["metrics"]["completed"] == 2:
            break
        time.sleep(0.1)
    assert s["metrics"]["completed"] == 2
    assert any(e["action"] == "DROPOFF" for e in s["events"])


def test_bad_call_rejected(dashboard):
    with pytest.raises(urllib.error.HTTPError):
        post(dashboard[0] + "/api/call", {"src": 0, "target": 99})


def test_state_exposes_sensor_telemetry(dashboard):
    s = json.loads(get(dashboard[0] + "/api/state")[1])
    sensors = s["elevators"][0]["sensors"]
    assert {"current_speed", "position", "weight_load_kg", "vibration_level", "door_obstructed"} <= set(sensors)
    assert s["esp32"]["enabled"] is False


def test_obstruct_toggle(dashboard):
    url, session = dashboard
    s = post(url + "/api/control", {"action": "obstruct", "car": 1, "on": True})
    assert s["elevators"][1]["sensors"]["door_obstructed"] is True
    assert "DOOR_OBSTRUCTED" in s["elevators"][1]["sensors"]["alerts"]
    s = post(url + "/api/control", {"action": "obstruct", "car": 1, "on": False})
    assert s["elevators"][1]["sensors"]["door_obstructed"] is False
    with pytest.raises(urllib.error.HTTPError):
        post(url + "/api/control", {"action": "obstruct", "car": 9, "on": True})


def test_compare_endpoint_uses_loaded_traffic(dashboard):
    url, session = dashboard
    n = len(session.sim.requests)
    c = post(url + "/api/compare", {})
    assert c["source"] == "session" and c["requests"] == n > 0
    assert sorted(r["algorithm"] for r in c["results"]) == ["DD", "FCFS", "SCAN"]
    assert {"avg_wait", "avg_total", "total_stops"} <= set(c["dd_improvement_pct"]["FCFS"])
    assert json.loads(get(url + "/api/compare")[1])["requests"] == n


def test_output_csv_download(dashboard):
    url, session = dashboard
    post(url + "/api/control", {"action": "reset", "traffic": False})
    post(url + "/api/call", {"src": 0, "dst": 4})
    for _ in range(30):
        post(url + "/api/control", {"action": "step"})
    with urllib.request.urlopen(url + "/api/export/output.csv", timeout=5) as r:
        assert "attachment" in r.headers["Content-Disposition"]
        text = r.read().decode()
    rows = parse_output_csv(text)
    assert text.splitlines()[0] == "request_id,time_s,src,dst,elevator_id,event,floor"
    assert [r["event"] for r in rows] == ["ASSIGN", "PICKUP", "DROPOFF"]
    check_output_consistency(rows)


def test_dashboard_on_example_config(example_cfg):
    srv, session = serve(example_cfg, port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        s = json.loads(get(url + "/api/state")[1])
        assert s["floors"] == [-2, 20] and s["lobby"] == 0 and -1 in s["building_floors"]
        assert [e["name"] for e in s["elevators"]] == ["E1", "E2"]
        assert s["elevators"][1]["pos"] == 10 and 5 not in s["elevators"][1]["floors"]
        assert post(url + "/api/call", {"src": -2, "dst": 15})["request_id"].startswith("M")
        with pytest.raises(urllib.error.HTTPError):
            post(url + "/api/call", {"src": 0, "dst": 21})               # rule 6
    finally:
        session.stop()
        srv.shutdown()


def test_esp32_mode_reports_link_status_and_rtt(cfg):
    from tools.esp32_emulator import start_emulator
    emu, port = start_emulator()
    c = cfg.with_overrides(simulation={"allocation_mode": "ESP32", "algorithm": "DD"},
                           esp32={"host": "127.0.0.1", "port": port})
    srv, session = serve(c, port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        post(url + "/api/call", {"src": 0, "dst": 5})
        post(url + "/api/control", {"action": "step"})
        deadline = time.time() + 10
        while time.time() < deadline:
            e = json.loads(get(url + "/api/state")[1])["esp32"]
            if e["connected"] and e["rtt_ms"] is not None:
                break
            time.sleep(0.1)
        assert e["enabled"] and e["connected"] is True and e["rtt_ms"] > 0
        assert e["transport"] == "HTTP" and e["endpoint"] == f"127.0.0.1:{port}"
        assert e["last_source"] == "ESP32-HTTP" and e["remote_allocations"] >= 1
        # switching to an unreachable board flips the indicator to offline
        post(url + "/api/control", {"action": "reset", "mode": "ESP32", "esp32_port": 1})
        deadline = time.time() + 10
        while time.time() < deadline:
            e = json.loads(get(url + "/api/state")[1])["esp32"]
            if e["connected"] is False:
                break
            time.sleep(0.1)
        assert e["connected"] is False and e["last_error"]
    finally:
        session.stop()
        srv.shutdown()
        emu.shutdown()


# ------------------------------------------------------------------ 3D race
def test_race_endpoint_shape_and_same_calls(dashboard):
    url, _ = dashboard
    r = json.loads(get(url + "/api/race?profile=up_peak&rate=8&duration=120&seed=3")[1])
    assert r["algorithms"] == ["FCFS", "SCAN", "DD"]
    assert r["labels"]["DD"] == "Same Destination Together"
    assert r["floors"] == [0, 9] and r["cars"] == 3 and r["requests"] > 0
    frames = r["frames"]
    ts = [f["t"] for f in frames]
    assert ts == sorted(ts) and ts[0] == 0.0
    assert all(abs((b - a) - r["frame_dt"]) < 1e-6 for a, b in zip(ts, ts[1:]))
    for f in frames:
        assert len(f["s"]) == 3
        for sim in f["s"]:
            assert len(sim["c"]) == 3 and len(sim["k"]) == 4
            for pos, door, d, riders in sim["c"]:
                assert 0 <= pos <= 9 and 0.0 <= door <= 1.0 and d in (-1, 0, 1) and len(riders) <= 8
            for floor, target, car in sim["w"]:
                assert 0 <= floor <= 9 and 0 <= target <= 9 and floor != target and 0 <= car < 3
    # every algorithm delivers the identical call list and the race stops once all have finished
    last = frames[-1]["s"]
    assert [s["k"][0] for s in last] == [r["requests"]] * 3
    assert all(r["finish_time"][a] is not None for a in r["algorithms"])
    assert ts[-1] >= max(r["finish_time"].values())
    assert [s["requests"] for s in r["summary"]] == [r["requests"]] * 3


def test_race_shows_waiting_and_riding_passengers(dashboard):
    url, _ = dashboard
    r = json.loads(get(url + "/api/race?profile=up_peak&rate=20&duration=60&seed=1")[1])
    sims = [s for f in r["frames"] for s in f["s"]]
    assert any(s["w"] for s in sims) and any(c[3] for s in sims for c in s["c"])
    assert any(c[1] == 1.0 for s in sims for c in s["c"])          # doors fully open at some point


def test_race_defaults_to_live_profile_and_validates(dashboard):
    url, session = dashboard
    r = json.loads(get(url + "/api/race?duration=60")[1])
    assert r["profile"] == session.profile and r["rate"] == session.rate
    with pytest.raises(urllib.error.HTTPError):
        get(url + "/api/race?profile=bogus")
    post(url + "/api/control", {"action": "reset", "traffic": False})
    with pytest.raises(urllib.error.HTTPError):                   # manual mode, no calls yet
        get(url + "/api/race?profile=session")
    post(url + "/api/call", {"src": 0, "dst": 7})
    r = json.loads(get(url + "/api/race?profile=session&duration=60")[1])
    assert r["requests"] == 1 and r["profile"] == "session"


def test_index_has_3d_race_view(dashboard):
    body = get(dashboard[0] + "/")[1].decode()
    assert 'id="raceView"' in body and "three@0.128.0" in body and "ELEVATOR RACE" in body
    assert 'id="cv"' in body and 'id="tele"' in body and "/api/export/output.csv" in body
