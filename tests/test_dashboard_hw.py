"""ESP32 Live view backend (/api/hw/*): proxy, TX/RX capture, parity, log.

Runs against tools/esp32_emulator.py (the real MicroPython firmware handler),
so no board is needed.
"""
import json
import socket
import threading
import urllib.error
import urllib.request

import pytest

from src.gui.dashboard import serve
from src.gui.hardware import DEFAULT_HW_HOST, check_endpoint
from tools.esp32_emulator import start_emulator


@pytest.fixture
def hw(cfg):
    emu, emu_port = start_emulator()
    srv, session = serve(cfg, port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", session, emu_port
    session.stop()
    srv.shutdown()
    emu.shutdown()


def get(url):
    with urllib.request.urlopen(url, timeout=10) as r:
        return json.loads(r.read())


def post(url, body):
    req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read())


def post_status(url, body):
    try:
        post(url, body)
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())
    return 200, None


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_info_defaults(hw):
    url, session, _ = hw
    i = get(url + "/api/hw/info")
    assert i["host"] == DEFAULT_HW_HOST and i["port"] == 80
    assert i["presets"] == ["live", "busy", "idle"]
    assert i["floors"] == list(session.base_cfg.contract.building.floors)
    assert i["cars"] == [e.id for e in session.base_cfg.contract.building.elevators]


def test_health_online_and_offline(hw):
    url, _, port = hw
    h = get(url + f"/api/hw/health?host=127.0.0.1&port={port}")
    assert h["online"] is True and h["status"] == 200 and h["ms"] > 0
    assert h["rx_json"]["status"] == "ok" and json.loads(h["rx_payload"]) == h["rx_json"]
    d = get(url + f"/api/hw/health?host=127.0.0.1&port={free_port()}")
    assert d["online"] is False and d["error"] and d["status"] is None


@pytest.mark.parametrize("preset", ["live", "busy", "idle"])
def test_allocate_captures_tx_rx_and_matches_reference(hw, preset):
    url, _, port = hw
    r = post(url + "/api/hw/allocate", {"host": "127.0.0.1", "port": port, "src": 0, "dst": 7, "preset": preset})
    assert r["error"] is None and r["status"] == 200 and r["ms"] > 0
    assert r["url"] == f"http://127.0.0.1:{port}/allocate" and r["method"] == "POST"
    assert r["tx_payload"]["req"] == {"id": r["request_id"], "src": 0, "dst": 7}
    assert r["tx_payload"]["elevators"] and all("phys" in c for c in r["tx_payload"]["elevators"])
    assert r["tx_bytes"] == len(json.dumps(r["tx_payload"], separators=(",", ":")))
    assert json.loads(r["rx_payload"]) == r["rx_json"] and r["rx_bytes"] > 0
    assert r["esp_id"] == r["rx_json"]["elevator_id"] == r["ref_id"]
    assert r["match"] is True and r["costs_match"] is True
    assert len(r["ref_costs"]) == len(r["tx_payload"]["elevators"])


def test_random_batch_is_logged_in_order(hw):
    url, _, port = hw
    recs = [post(url + "/api/hw/allocate", {"host": "127.0.0.1", "port": port, "random": True, "preset": "busy"})
            for _ in range(8)]
    assert all(r["match"] for r in recs)
    assert all(r["src"] != r["dst"] for r in recs)
    log = get(url + "/api/hw/log")
    assert [e["seq"] for e in log["entries"]] == [r["seq"] for r in recs]
    tail = get(url + f"/api/hw/log?since={recs[5]['seq']}&epoch={log['epoch']}")
    assert [e["seq"] for e in tail["entries"]] == [recs[6]["seq"], recs[7]["seq"]]


def test_clear_log_and_resync(hw):
    url, _, port = hw
    post(url + "/api/hw/allocate", {"host": "127.0.0.1", "port": port, "src": 0, "dst": 3})
    old = get(url + "/api/hw/log")
    cleared = post(url + "/api/hw/clear", {})
    assert cleared["entries"] == [] and cleared["epoch"] != old["epoch"]
    r = post(url + "/api/hw/allocate", {"host": "127.0.0.1", "port": port, "src": 3, "dst": 0})
    # a client still on the old epoch gets the full new log, not "since"
    again = get(url + f"/api/hw/log?since={old['last']}&epoch={old['epoch']}")
    assert [e["seq"] for e in again["entries"]] == [r["seq"]]


def test_unreachable_board_is_reported_not_raised(hw):
    url, _, _ = hw
    r = post(url + "/api/hw/allocate", {"host": "127.0.0.1", "port": free_port(), "src": 0, "dst": 5})
    assert r["error"] and r["status"] is None and r["match"] is None and r["esp_id"] is None
    assert r["ref_id"] is not None                      # the PC reference still answers
    assert get(url + "/api/hw/log")["entries"][-1]["seq"] == r["seq"]


def test_bad_input_rejected(hw):
    url, _, port = hw
    base = {"host": "127.0.0.1", "port": port}
    assert post_status(url + "/api/hw/allocate", {**base, "src": 2, "dst": 2})[0] == 400
    assert post_status(url + "/api/hw/allocate", {**base, "src": 0, "dst": 99})[0] == 400
    assert post_status(url + "/api/hw/allocate", {**base, "src": 0, "dst": 1, "preset": "nope"})[0] == 400
    assert post_status(url + "/api/hw/allocate", {"host": "bad host!", "src": 0, "dst": 1})[0] == 400
    with pytest.raises(urllib.error.HTTPError) as exc:
        get(url + "/api/hw/health?host=a/b")
    assert exc.value.code == 400


def test_inspector_never_touches_the_live_run(hw):
    url, session, port = hw
    before = len(session.sim.requests)
    for preset in ("live", "busy", "idle"):
        post(url + "/api/hw/allocate", {"host": "127.0.0.1", "port": port, "random": True, "preset": preset})
    assert len(session.sim.requests) == before


@pytest.mark.parametrize("host,port", [("192.168.1.191", 80), ("esp32.local", "8080"), ("localhost", None)])
def test_check_endpoint_accepts(host, port):
    assert check_endpoint(host, port)[0] == host


@pytest.mark.parametrize("host,port", [("", 80), ("http://x", 80), ("a b", 80), ("ok", 0), ("ok", 70000), ("ok", "x")])
def test_check_endpoint_rejects(host, port):
    with pytest.raises(ValueError):
        check_endpoint(host, port)


def test_index_has_esp32_live_view(hw):
    with urllib.request.urlopen(hw[0] + "/", timeout=5) as r:
        body = r.read().decode()
    for marker in ('id="hwView"', 'id="btnHw"', 'id="hwTx"', 'id="hwRx"', 'id="hwLog"', 'id="hwBatch"',
                   "/api/hw/allocate", "/api/hw/health"):
        assert marker in body
