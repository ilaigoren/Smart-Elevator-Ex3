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
