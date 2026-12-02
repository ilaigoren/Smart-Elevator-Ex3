"""Hardware-in-the-loop tests.

The real MicroPython firmware module is executed under CPython by
``tools/esp32_emulator.py`` and reached over a real TCP socket, so these tests
cover the PC bridge, the JSON wire protocol and the firmware request
handling.  Set ``ESP32_HOST`` (and optionally ``ESP32_PORT``) to run the same
checks against a physical board.
"""
import json
import os
import socket

import pytest

from src.core.allocator import DestinationDispatchAllocator
from src.core.config import SimulationConfig
from src.core.esp32_bridge import BridgeError, Esp32HttpBridge, LocalBridge, make_bridge
from src.core.models import CallRequest
from src.generator.request_generator import RequestGenerator
from src.simulator.engine import Simulator, reference_bridge
from tests.conftest import PHYS, car, example_contract, make_cfg, small_contract
from tools.esp32_emulator import load_firmware, start_emulator

SMALL = SimulationConfig.from_dict(small_contract())


@pytest.fixture(scope="module")
def esp32():
    host = os.environ.get("ESP32_HOST")
    if host:
        yield host, int(os.environ.get("ESP32_PORT", 80))
        return
    srv, port = start_emulator()
    yield "127.0.0.1", port
    srv.shutdown()


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_health_endpoint(esp32):
    b = Esp32HttpBridge(*esp32, config=SMALL)
    h = b.health()
    assert h["status"] == "ok" and h["algo"] == "DD"


def test_remote_decision_equals_local(esp32):
    b = Esp32HttpBridge(*esp32, config=SMALL)
    local = DestinationDispatchAllocator(SMALL)
    states = [car(id=0, pos=9, dir=-1, riders=[0]), car(id=1, pos=2, waiting=[[2, 8]]), car(id=2, pos=5)]
    r = CallRequest("R7", 3.0, 2, 8)
    res = b.allocate(r, states)
    assert res.source == "ESP32-HTTP"
    assert res.elevator_id == local.select(r, states)
    assert res.costs == pytest.approx(local.last_costs)
    assert res.latency_ms > 0


@pytest.mark.parametrize("contract", ["small", "example"])
def test_full_simulation_esp32_matches_local(esp32, contract):
    """Firmware vs in-process DD on the same exact snapshots (per-car physics,
    express car E2 on the example config)."""
    cfg = make_cfg(small_contract() if contract == "small" else example_contract())
    requests = RequestGenerator(cfg.contract, "lunch", seed=4, rate_per_min=10, duration_sec=300).generate()
    remote_cfg = cfg.with_overrides(simulation={"allocation_mode": "ESP32"},
                                    esp32={"host": esp32[0], "port": esp32[1], "fallback_to_local": False})
    remote = Simulator(remote_cfg, requests)
    assert remote.bridge.name == "ESP32-HTTP"
    rs = remote.run().summary
    local = Simulator(cfg, requests, bridge=reference_bridge(cfg))
    ls = local.run().summary
    assert remote.metrics.output_csv() == local.metrics.output_csv()
    assert rs["fallbacks"] == 0
    for k in ("completed", "avg_wait", "avg_total", "total_stops"):
        assert rs[k] == ls[k]
    assignments_r = {p.rid: p.elevator_id for p in remote.metrics.passengers.values()}
    assert all(a.source == "ESP32-HTTP" for a in remote.metrics.allocations.values())
    assert len(assignments_r) == len(requests)


def test_unreachable_board_falls_back_to_local():
    local = DestinationDispatchAllocator(SMALL)
    b = Esp32HttpBridge("127.0.0.1", free_port(), SMALL, fallback=local, timeout_sec=0.2)
    res = b.allocate(CallRequest("R1", 0.0, 1, 5), [car(id=0), car(id=1, pos=1)])
    assert res.source == "FALLBACK" and res.elevator_id == 1
    assert b.errors


def test_unreachable_board_without_fallback_raises():
    b = Esp32HttpBridge("127.0.0.1", free_port(), SMALL, fallback=None, timeout_sec=0.2)
    with pytest.raises(BridgeError):
        b.allocate(CallRequest("R1", 0.0, 1, 5), [car(id=0)])


def test_esp32_mode_requires_dd(cfg):
    bad = cfg.with_overrides(simulation={"allocation_mode": "ESP32", "algorithm": "SCAN"})
    with pytest.raises(BridgeError):
        make_bridge(bad, DestinationDispatchAllocator(SMALL))


def test_bridge_sends_only_cars_serving_both_floors(esp32, example):
    b = Esp32HttpBridge(*esp32, config=example)
    states = [{**car(id=0, pos=-2), "phys": example.elevators[0].physics()},
              {**car(id=1, pos=0), "phys": example.elevators[1].physics()}]
    res = b.allocate(CallRequest("R1", 0.0, 0, 5), states)          # E2 skips floor 5
    assert res.elevator_id == 0 and len(res.costs) == 1


def test_local_bridge_reports_latency():
    res = LocalBridge(DestinationDispatchAllocator(SMALL)).allocate(CallRequest("R1", 0, 0, 4), [car()])
    assert res.source == "LOCAL" and res.elevator_id == 0 and res.latency_ms >= 0


# -------------------------------------------- firmware protocol (no socket)
def test_firmware_http_routes():
    fw = load_firmware()
    assert fw.handle_http("GET", "/health", b"")[0] == 200
    assert fw.handle_http("GET", "/nope", b"")[0] == 404
    assert fw.handle_http("POST", "/allocate", b"{not json")[0] == 400
    assert fw.handle_http("POST", "/allocate", b'{"req": {}}')[0] == 400
    payload = {"req": {"id": "R1", "src": 0, "dst": 5}, "elevators": [car(id=0)]}
    status, body = fw.handle_http("POST", "/allocate", json.dumps(payload).encode())
    assert status == 200 and body["elevator_id"] == 0 and "compute_us" in body


def test_firmware_ble_framing():
    fw = load_firmware()
    payload = {"req": {"id": "R3", "src": 2, "dst": 0}, "elevators": [car(id=0), car(id=1, pos=2)],
               "params": PHYS}
    out = fw.handle_line(json.dumps(payload).encode())
    assert out.endswith(b"\n")
    assert json.loads(out)["elevator_id"] == 1
    assert b"error" in fw.handle_line(b"garbage")


def test_http_response_format():
    fw = load_firmware()
    raw = fw.http_response(200, {"a": 1})
    head, _, body = raw.partition(b"\r\n\r\n")
    assert head.startswith(b"HTTP/1.1 200 OK") and b"Content-Length: %d" % len(body) in head


def test_circuit_breaker_stops_hammering_a_dead_board():
    local = DestinationDispatchAllocator(SMALL)
    b = Esp32HttpBridge("127.0.0.1", free_port(), SMALL, fallback=local, timeout_sec=0.2)
    for i in range(10):
        assert b.allocate(CallRequest(f"R{i}", 0.0, 1, 5), [car(id=0)]).source == "FALLBACK"
    assert len(b.errors) == b.BREAKER_THRESHOLD      # only the first attempts hit the network
