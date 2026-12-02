"""The ESP32 firmware must run *exactly* the same Destination Dispatch logic.

* MicroPython: ``esp32/micropython/dd_core.py`` must be byte-identical to
  ``src/core/dd_core.py`` and use only MicroPython-safe constructs.
* Arduino C++: ``dd_core.h`` is compiled on the host with g++ and fed the
  same scenarios as the Python reference; decisions and costs must match.
"""
import ast
import random
import shutil
import subprocess

import pytest

from src.core import dd_core
from src.generator.request_generator import RequestGenerator
from src.simulator.engine import Simulator
from tests.conftest import PHYS  # noqa: F401  (documented default physics)


def test_micropython_copy_is_identical(repo_root):
    ref = (repo_root / "src/core/dd_core.py").read_bytes()
    fw = (repo_root / "esp32/micropython/dd_core.py").read_bytes()
    assert fw == ref, "run: cp src/core/dd_core.py esp32/micropython/dd_core.py"


def test_dd_core_is_micropython_safe(repo_root):
    tree = ast.parse((repo_root / "src/core/dd_core.py").read_text())
    for node in ast.walk(tree):
        assert not isinstance(node, (ast.Import, ast.ImportFrom)), "dd_core must not import anything"
        assert not isinstance(node, (ast.AnnAssign,)), "no annotations"
        if isinstance(node, ast.FunctionDef):
            assert node.returns is None and all(a.annotation is None for a in node.args.args)
        assert not isinstance(node, (ast.ClassDef, ast.Lambda, ast.ListComp, ast.DictComp, ast.SetComp)), \
            "keep the core trivially portable to C++"


# ---------------------------------------------------------------- C++ port
def _scenarios(cfg, n_random=300):
    """Realistic snapshots captured from a running simulation + random states."""
    rng = random.Random(123)
    out = []
    reqs = RequestGenerator(cfg.contract, "lunch", seed=5, rate_per_min=25, duration_sec=400).generate()
    sim = Simulator(cfg, reqs)
    while not sim.finished():
        sim.step()
        if int(sim.now / sim.dt) % 97 == 0:
            src = rng.randint(0, 9)
            dst = rng.choice([f for f in range(10) if f != src])
            out.append((src, dst, sim.building.snapshots()))
    for _ in range(n_random):
        states = []
        for i in range(rng.randint(1, 6)):
            cap = rng.randint(1, 10)
            moving = rng.random() < 0.4
            d = rng.choice([-1, 0, 1]) if not moving else rng.choice([-1, 1])
            pos = rng.randint(0, 9) + (rng.random() if moving else 0.0)
            pos = min(pos, 9.0)
            riders = [rng.randint(0, 9) for _ in range(rng.randint(0, cap))] if d else []
            waiting = []
            for _ in range(rng.randint(0, 6)):
                s = rng.randint(0, 9)
                waiting.append([s, rng.choice([f for f in range(10) if f != s])])
            phys = {"vmax": rng.choice([0.8, 1.0, 1.6]), "acc": rng.choice([0.3, 0.5, 1.0]),
                    "door_open": 2.0, "door_close": rng.choice([2.0, 2.5]), "board": rng.choice([1.0, 1.2])}
            v = round(rng.random() * phys["vmax"], 4) if moving else 0.0
            states.append({"id": i, "pos": round(pos, 4), "dir": d, "moving": moving, "v": v,
                           "busy": round(rng.random() * 5, 3), "cap": cap, "riders": riders, "waiting": waiting,
                           "phys": phys})
        src = rng.randint(0, 9)
        out.append((src, rng.choice([f for f in range(10) if f != src]), states))
    return out


def _encode(scenarios) -> str:
    lines = [str(len(scenarios))]
    for src, dst, states in scenarios:
        lines.append(f"{src} {dst} {len(states)}")
        for s in states:
            w = " ".join(f"{a} {b}" for a, b in s["waiting"])
            r = " ".join(str(x) for x in s["riders"])
            p = s["phys"]
            lines.append(f"{s['id']} {s['pos']!r} {s['dir']} {int(s['moving'])} {s['v']!r} {s['busy']!r} {s['cap']} "
                         f"{p['vmax']!r} {p['acc']!r} {p['door_open']!r} {p['door_close']!r} {p['board']!r} "
                         f"{len(s['riders'])} {r} {len(s['waiting'])} {w}")
    return "\n".join(lines) + "\n"


@pytest.mark.skipif(shutil.which("g++") is None, reason="g++ not installed")
def test_cpp_port_matches_python(cfg, repo_root, tmp_path):
    exe = tmp_path / "dd_harness"
    subprocess.run(["g++", "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", "-o", str(exe),
                    str(repo_root / "tests/cpp/dd_core_harness.cpp")], check=True)
    scen = _scenarios(cfg)
    assert len(scen) > 300
    out = subprocess.run([str(exe)], input=_encode(scen), capture_output=True, text=True, check=True).stdout
    lines = out.strip().splitlines()
    assert len(lines) == len(scen)
    for (src, dst, states), line in zip(scen, lines):
        parts = line.split()
        best_py, costs_py = dd_core.choose_elevator(states, src, dst, None)
        assert int(parts[0]) == best_py
        assert [float(x) for x in parts[1:]] == pytest.approx(costs_py, rel=1e-9, abs=1e-6)
