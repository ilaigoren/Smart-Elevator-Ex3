"""Smoke tests for the web dashboard API (server bound to an ephemeral port)."""
import json
import threading
import time
import urllib.request

import pytest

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
    r = post(url + "/api/call", {"src": 0, "target": 6})
    assert r["request_id"] == 0
    post(url + "/api/control", {"action": "start", "speed": 100})
    deadline = time.time() + 10
    while time.time() < deadline:
        s = json.loads(get(url + "/api/state")[1])
        if s["metrics"]["completed"] == 1:
            break
        time.sleep(0.1)
    assert s["metrics"]["completed"] == 1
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


def test_unified_csv_download(dashboard):
    url, session = dashboard
    post(url + "/api/control", {"action": "reset", "traffic": False})
    post(url + "/api/call", {"src": 0, "target": 4})
    for _ in range(30):
        post(url + "/api/control", {"action": "step"})
    with urllib.request.urlopen(url + "/api/export/unified.csv", timeout=5) as r:
        assert "attachment" in r.headers["Content-Disposition"]
        text = r.read().decode()
    lines = text.strip().splitlines()
    assert lines[0].startswith("event_type,time,src,target,elevator_id,timestamp,floor,action")
    assert lines[1].startswith("REQUEST,0.000,0,4,")
    assert any(l.startswith("STOP,") and ",DROPOFF," in l for l in lines)


def test_esp32_mode_reports_link_status_and_rtt(cfg):
    from tools.esp32_emulator import start_emulator
    emu, port = start_emulator()
    c = cfg.with_overrides(simulation={"allocation_mode": "ESP32", "algorithm": "DD"},
                           esp32={"host": "127.0.0.1", "port": port})
    srv, session = serve(c, port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        post(url + "/api/call", {"src": 0, "target": 5})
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
