<div align="center">

# 🛗 Smart Elevator System: Destination Dispatch

**An online elevator group controller, from the formal model to ESP32 firmware**

*Ariel University · Ex3 · Smart Elevator Allocation*

[![Python](https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white)](requirements.txt)
[![Tests](https://img.shields.io/badge/pytest-251%20passed%20%7C%201%20skipped-2ea44f?logo=pytest&logoColor=white)](docs/testing_strategy.md)
[![Contract](https://img.shields.io/badge/CONTRACT.md-compliant-2ea44f)](CONTRACT.md)
[![ESP32](https://img.shields.io/badge/ESP32-Arduino%20C%2B%2B%20%7C%20MicroPython-E7352C?logo=espressif&logoColor=white)](esp32/README.md)
[![Three.js](https://img.shields.io/badge/Three.js-3D%20visualization-000000?logo=threedotjs&logoColor=white)](src/gui/static/index.html)
[![Dependencies](https://img.shields.io/badge/deps-jsonschema-blue)](requirements.txt)

</div>

---

## Executive summary

In a **Destination Dispatch (DD)** building, a passenger enters the **destination floor** at the
hall panel instead of pressing ▲/▼, and the controller immediately names the elevator to board.
This repository implements that system end to end:

- **Model.** A formal online optimisation problem: minimise each passenger's total time from call to arrival.
- **Algorithm.** A minimum-marginal-cost DD allocator. It replays each elevator's exact route with and
  without the new call and picks the elevator where the call adds the least total time.
- **Baselines.** **SCAN** (nearest elevator by sweep distance) and **FCFS** (shortest queue, no ride sharing).
- **Shared contract.** Generator, algorithm and simulator are three independent programs that talk
  only through the class contract ([CONTRACT.md](CONTRACT.md)): any team's config, `requests.csv`,
  allocator or simulator plugs in.
- **Simulation.** A deterministic building simulator with the contract's exact kinematics
  (constant acceleration, cruise, symmetric deceleration), door times and seeded per-passenger
  boarding times, plus a traffic generator with four profiles.
- **GUI.** A dependency-free web dashboard with a 2D engineering view, live cabin sensors and fault
  injection, plus a **3D Three.js race** of FCFS vs SCAN vs DD.
- **Hardware.** The same DD core runs on an **ESP32** (MicroPython *and* Arduino C++) over **WiFi or
  BLE**. A PC emulator runs the real firmware for hardware-in-the-loop (HIL) tests.
- **Verification.** **252 pytest tests: 251 pass, 1 is skipped** (C++ parity is skipped when `g++` is
  not installed).

> **Headline result.** DD gives the lowest average total time on every traffic profile:
> **−16.6 % to −33.0 % vs SCAN** and **−86 % to −91 % vs FCFS**
> (floors −2…19, 3 local elevators + 1 express elevator, 12 calls/min, mean of 3 seeds).

---

## 📜 Shared class contract (CONTRACT.md)

The course contract defines every message between the three components. This repository follows it
strictly; the schema is [docs/elevator-contract.schema.json](docs/elevator-contract.schema.json),
copied verbatim from [CONTRACT.md](CONTRACT.md) (a test checks they are identical).

```mermaid
flowchart LR
    CFG[["SimulationConfig<br/>(any contract JSON)"]]
    GEN["① Request generator<br/>python -m src.generator.request_generator"]
    SIM["③ Simulator<br/>python -m src.main"]
    ALG["② Allocation algorithm<br/>python -m src.algorithm (JSON Lines)"]
    OUT[("output.csv<br/>ASSIGN · PICKUP · DROPOFF")]
    CFG --> GEN & SIM & ALG
    GEN -- "requests.csv<br/>request_id,time_s,src,dst" --> SIM
    SIM -- "ElevatorState + Request" --> ALG
    ALG -- "Response {request_id, elevator_id}" --> SIM
    SIM --> OUT
```

| Contract item | Where | How it is enforced |
|---|---|---|
| `SimulationConfig` schema (draft 2020-12, `additionalProperties: false` everywhere) | [src/core/contract.py](src/core/contract.py), [src/core/config.py](src/core/config.py) | `jsonschema` on load; every message (`Request`, `Response`, `ElevatorState`, CSV rows) validated too |
| `Floors` as `{"min","max"}` **or** `list[int]`, negative basements, express elevators | `FloorSet` in [config.py](src/core/config.py) | both forms round-trip unchanged |
| Section 13 rules 1–5, 7 (ids, subsets, `initial_floor`, `max ≥ min`, `min ≤ mean`, lobby) | `SimulationConfig.from_dict` | raise `ContractError` naming the field |
| Rule 6 (`src ≠ dst`, some elevator stops at both) | `SimulationConfig.check_request` | generator only emits valid pairs; simulator and algorithm reject invalid ones |
| Rule 8 (`Response.elevator_id` stops at `src` and `dst`) | `SimulationConfig.check_response` | every allocator filters candidates; the simulator re-checks every `Response`, even from external programs |
| Section 7 kinematics + door times | [src/core/elevator.py](src/core/elevator.py), [src/core/dd_core.py](src/core/dd_core.py) | analytic trapezoid/triangle profile, exact at any time step |
| Seeded `boarding_time_s` (normal, clamped at `min`) | `Simulator._dispatch` | one standard-normal draw per request from `Random(seed)`, in request order, so it is the same for every algorithm |
| `requests.csv` (Section 11) | [src/core/contract.py](src/core/contract.py) | exact header, UTF-8, sorted by `time_s` (unique times, ids `R1…`) |
| `output.csv` (Section 12) | [src/core/metrics.py](src/core/metrics.py) | exact 7-column header, 3 rows per request, consistency checker in tests |

**Three independent modules.** The algorithm package [src/algorithm/](src/algorithm/) imports nothing
from the simulator or generator (a test enforces this). It keeps its own model of each elevator, corrected
by `ElevatorState` reports. The simulator reaches it only through contract messages, in-process
(`--algorithm dd|scan|fcfs`) or as any external JSON Lines program (`--algorithm external`). Both paths
produce byte-identical `output.csv` files.

---

## 📸 Visual showcase

The GUI has two views. Toggle between them with the **3D race view / Engineering view** button in the header.

### 1. 2D Engineering & Live Cabin Telemetry View

![Live dashboard: four shafts, waiting passengers labelled destination·car, live KPIs](docs/results/dashboard.png)

- **Multi-elevator shaft monitor.** Live elevator positions, direction arrows, door animation, load bars and
  queued stops. Each waiting passenger is shown as `↑destination·car`, as on a real DD hall panel.
- **Live KPIs.** Average wait, average and total travel time, p95 wait, completed requests and stops made.
- **Controls.** Start, pause, single step, speed 1–100×, algorithm, traffic profile and rate, and
  **manual destination calls** (*From → To → Call*).
- **Cabin telemetry & sensors.** For each elevator, every tick:
  | Sensor | Meaning |
  |---|---|
  | `current_speed` | Signed encoder speed in floors/s, ramped through accel/decel |
  | `position` | Elevator position in floors |
  | `weight_load_kg` | Sum of passenger masses, each ~N(75, 12) kg and deterministic per request |
  | `vibration_level` | RMS m/s², rises with speed and door motion |
  | `door_obstructed` | Light-curtain fault flag |

  Derived alerts: `DOOR_OBSTRUCTED`, `OVERLOAD`, `HIGH_VIBRATION`.
- **Door-obstruction fault injection.** **Block** holds an elevator's doors open at its floor. Every allocator
  then adds a **10⁶ s dynamic penalty** to that elevator (`OBSTRUCTED_PENALTY` in
  [src/core/allocator.py](src/core/allocator.py)), so it receives no new calls unless every elevator is blocked.
  **Clear** releases it.

  ![ESP32 HIL mode with a door-obstruction fault on elevator C](docs/results/dashboard_esp32_fault.png)
  *ESP32 mode: the header shows link status, `/health` RTT and a sparkline. Elevator C is blocked (⚠ DOOR).*
- **Algorithm comparison.** **Compare all algorithms** replays the live run's exact calls through FCFS,
  SCAN and DD and shows per-KPI bar charts and DD's relative change.

  ![In-dashboard algorithm comparison on 380 up-peak calls](docs/results/dashboard_compare.png)
- **Contract CSV export.** **Download output CSV** returns the contract `output.csv`
  (requirement #10, see [below](#-output-format-contract-section-12--requirement-10)).

### 2. 3D Elevator Race View (Three.js)

Three glass towers stand side by side and replay the **same calls on the same clock**:

| Tower | Algorithm | Label in the HUD |
|---|---|---|
| 1 | **FCFS** | First Come, First Served |
| 2 | **SCAN** | One-Way Sweep |
| 3 | **DD** | Same Destination Together |

- **Passenger avatars** wait at the floors and ride the elevators. They are coloured by destination floor
  on a ramp legend.
- **HUD.** "ELEVATOR RACE" panel with one lane per algorithm. Each lane has a live **progress bar**
  (passengers delivered out of the total), average wait, stops, and the finishing place.
- **Playback.** Play/pause, 1× / 2× / 5× / 10× speed and a timeline scrubber.
- **Camera presets.** Front, isometric and top, with orbit controls.
- **Race setup.** Traffic profile (or the *live-run calls*), calls/min, window length and seed. The
  backend is [src/simulator/race.py](src/simulator/race.py), served at `GET /api/race`.

> The 3D view loads Three.js r128 from the jsDelivr CDN. Offline, the dashboard says so and falls back
> to the engineering view. No screenshot of the 3D view is committed yet. Run the dashboard to see it.

---

## 🏗️ System architecture

```mermaid
flowchart LR
    subgraph Inputs
        CFG["SimulationConfig JSON<br/>(contract, schema-validated)"]
        GEN["Request Generator<br/>uniform · up_peak · down_peak · lunch"]
        CSVIN["requests.csv<br/>request_id,time_s,src,dst"]
        MAN["Manual call<br/>(GUI / POST /api/call)"]
    end

    subgraph Simulation["Simulator (exact-time dispatch, analytic kinematics)"]
        SIM["Simulator<br/>src/simulator/engine.py"]
        BLD["Building + Elevators<br/>state machine, physics, sensors"]
        RACE["Race runner<br/>FCFS ‖ SCAN ‖ DD lock-step"]
    end

    subgraph Allocation["Allocation (contract messages)"]
        SVC["AllocatorService<br/>src/algorithm (in-process)"]
        EXT["Any JSON Lines allocator<br/>(subprocess)"]
        STR["Strategies: DD · SCAN · FCFS<br/>dd_core.py"]
    end

    subgraph HW["ESP32 or PC emulator (HIL)"]
        FW["Firmware: same DD core<br/>MicroPython / Arduino C++"]
    end

    subgraph Outputs
        MET["MetricsLogger"]
        OUT["output.csv<br/>ASSIGN · PICKUP · DROPOFF"]
        SUM["output_summary.json"]
        GUI["Web Dashboard<br/>2D telemetry + 3D race"]
    end

    CFG --> GEN --> CSVIN --> SIM
    CFG --> SIM & SVC
    MAN --> SIM
    SIM <--> BLD
    SIM -- "ElevatorState + Request → Response" --> SVC & EXT
    SVC --> STR
    SIM -- "exact snapshots (HTTP / BLE)" --> FW
    SIM --> MET --> OUT & SUM
    SIM --> RACE
    SIM -- "/api/state" --> GUI
    RACE -- "/api/race" --> GUI
    MET -- "/api/export/output.csv" --> GUI
```

In `LOCAL` and `EXTERNAL` mode the algorithm only ever sees contract messages. In `ESP32` mode the
simulator sends the firmware exact elevator snapshots (with each elevator's own physics) of the elevators that serve
both floors; the board is stateless, so each request carries the full state. Full diagrams are in [docs/HLD.md](docs/HLD.md) (components, runtime sequence,
PC ↔ ESP32 data flow) and [docs/LLD.md](docs/LLD.md) (class diagram, elevator state machine).

---

## ✅ Coverage of all 12 assignment requirements

| # | Requirement | Where it lives | Status |
|:-:|---|---|:-:|
| 1 | Repository structure | [Repository structure](#-repository-structure), `src/` · `esp32/` · `docs/` · `tests/` · `data/` · `tools/` | ✅ |
| 2 | Optimisation problem formulation | [docs/optimization_problem.md](docs/optimization_problem.md) | ✅ |
| 3 | High-Level Design (HLD) | [docs/HLD.md](docs/HLD.md) | ✅ |
| 4 | Low-Level Design (LLD) | [docs/LLD.md](docs/LLD.md) | ✅ |
| 5 | DD allocation algorithm | [src/core/dd_core.py](src/core/dd_core.py), [src/core/allocator.py](src/core/allocator.py), [docs/algorithm.md](docs/algorithm.md) | ✅ |
| 6 | JSON simulation config (contract `SimulationConfig`) | [data/sim_config.json](data/sim_config.json), [data/example.config.json](data/example.config.json), [src/core/config.py](src/core/config.py) | ✅ |
| 7 | Time-based request generator & traffic profiles | [src/generator/request_generator.py](src/generator/request_generator.py), [data/requests.csv](data/requests.csv) | ✅ |
| 8 | Full simulation & 2D/3D GUI | [src/simulator/engine.py](src/simulator/engine.py), [src/simulator/race.py](src/simulator/race.py), [src/gui/dashboard.py](src/gui/dashboard.py), [src/gui/static/index.html](src/gui/static/index.html) | ✅ |
| 9 | Testing strategy & pytest suite | [docs/testing_strategy.md](docs/testing_strategy.md), [tests/](tests/) | ✅ |
| 10 | Time-based output CSV (contract `output.csv`) | [src/core/metrics.py](src/core/metrics.py), [data/output.csv](data/output.csv) | ✅ |
| 11 | ESP32 WiFi/BLE in C++ & MicroPython + HIL emulator | [esp32/](esp32/), [src/core/esp32_bridge.py](src/core/esp32_bridge.py), [tools/esp32_emulator.py](tools/esp32_emulator.py) | ✅ |
| 12 | Results & conclusion | [docs/results_and_conclusion.md](docs/results_and_conclusion.md), [docs/results/](docs/results/), [src/benchmark.py](src/benchmark.py) | ✅ |

<details>
<summary><b>Step-by-step details for each requirement</b></summary>

#### 1 · Repository structure
The code is split into packages by concern: `src/core` (domain + contract), `src/algorithm`
(standalone allocator), `src/simulator`, `src/generator`, `src/gui`, `esp32/` firmware, `tools/`
emulator, `tests/`, `docs/` and `data/` (contract configs, sample traffic and sample output). See the [annotated tree](#-repository-structure).

#### 2 · Optimisation problem formulation
[docs/optimization_problem.md](docs/optimization_problem.md) defines the setting, the physical
parameters, the per-elevator state variables, the decision variables, the objective (minimise Σ total time
= arrival − call), the constraints (capacity, direction consistency, online causality and irrevocable
assignment) and the online approximation the DD algorithm uses.

#### 3 · High-Level Design
[docs/HLD.md](docs/HLD.md) covers the goals and drivers, a component view with responsibilities, the
runtime flow of one destination call, the PC ↔ ESP32 data flow and protocol, deployment views and the
key design decisions. All diagrams are Mermaid.

#### 4 · Low-Level Design
[docs/LLD.md](docs/LLD.md) contains the full class diagram, the `Elevator` state machine
(`IDLE → STARTING → MOVING → STOPPING → DOORS_OPENING → DOORS_OPEN → DOORS_CLOSING`), the public
interfaces of `config`, `models`, `allocator`, `esp32_bridge` and `engine`, the design patterns used
(Strategy, Factory, State machine, Observer/sink, Value objects, Adapter/Proxy, Template method) and
the output schemas.

#### 5 · Destination Dispatch allocation algorithm
- [src/core/dd_core.py](src/core/dd_core.py) is the **portable DD core** and the single source of truth.
  - **Routing rule:** `next_stop()` and `service_stop()` implement a destination-aware selective collective.
  - **Cost model:** `simulate()` → `marginal_cost()` → `choose_elevator()`. For each elevator *k* it computes
    Δₖ = cost(route + new call) − cost(route). The new passenger's journey plus the delay imposed on
    existing riders gives `argmin Δₖ`, with ties going to the lowest id.
  - It is MicroPython-safe: no `typing`, `dataclasses` or `enum`, only plain `dict`/`list`. An AST
    test enforces this.
- [src/core/allocator.py](src/core/allocator.py) defines `Allocator` (ABC) and three strategies:
  `DestinationDispatchAllocator`, `ScanAllocator` and `FCFSAllocator`. Each one considers only elevators
  whose `floors` contain both `src` and `dst`, and applies the door-fault penalty.
- [src/algorithm/service.py](src/algorithm/service.py) wraps them as the standalone contract
  algorithm (`AllocatorService`), with its own per-elevator model corrected by `ElevatorState` reports.
- [src/core/routing.py](src/core/routing.py) defines `CollectivePolicy` (DD, SCAN) and
  `SequentialPolicy` (FCFS, no ride sharing); routing is a property of the simulated elevator.
- Complexity and the reasoning behind the design are in [docs/algorithm.md](docs/algorithm.md).

#### 6 · JSON simulation config
Any contract `SimulationConfig` file works, e.g. [data/sim_config.json](data/sim_config.json) (this
project's tower: floors −2…19, three local elevators and an express elevator `E4` serving 0 and 10–19) or the
contract's own [data/example.config.json](data/example.config.json). Loading runs the JSON schema and
the Section 13 rules ([src/core/config.py](src/core/config.py)).

| Key | Meaning |
|---|---|
| `seed` | Seeds every random value of a run (traffic and boarding times) |
| `building.floors` | `{"min": -2, "max": 19}` or an explicit list |
| `building.metadata` | `building_type` (picks the default traffic profile), `lobby_floor`, `occupants` (default arrival rate = 1 %/min), `timezone`, `notes` |
| `building.elevators[]` | `id`, `floors` (subset, may skip floors), `initial_floor`, `max_weight_kg`, `max_persons`, `door_open_s`, `door_close_s`, `max_speed_floors_per_s`, `acceleration_floors_per_s2`, `boarding_time_s {mean, std, min}` |

Settings that are not part of the contract (time step, algorithm, traffic profile overrides, ESP32
link, output paths) are command-line flags with defaults in `SimConfig`; they never go in the JSON.

#### 7 · Time-based request generator & traffic profiles
[src/generator/request_generator.py](src/generator/request_generator.py) is a standalone CLI that
turns a config into a contract `requests.csv` (Poisson arrivals, ids `R1…`, unique ascending
`time_s`). It only emits requests that some elevator can serve (rule 6), so an express elevator never gets a
trip to a floor it skips.

| Profile | Mix |
|---|---|
| `uniform` | Random origin and destination |
| `up_peak` | 85 % lobby → other floors, 10 % inter-floor, 5 % back to the lobby |
| `down_peak` | Mirror image of up-peak |
| `lunch` | Half of the trips touch the lobby (half each way), the rest are inter-floor |

#### 8 · Full simulation & 2D/3D GUI
- [src/simulator/engine.py](src/simulator/engine.py) runs `Simulator` in 50 ms ticks for the GUI, but
  dispatches each call at its exact `time_s` and integrates the kinematics analytically, so results
  do not depend on the tick. The run drains until every passenger is delivered.
  `compare_algorithms()` replays one call list through all three algorithms.
- [src/core/elevator.py](src/core/elevator.py) is the per-elevator state machine: Section 7 motion
  (accelerate, cruise, decelerate), door times, per-passenger boarding, skipped floors, the sensors
  and the obstruction hold.
- [src/simulator/race.py](src/simulator/race.py) runs three simulators in lock-step and records compact
  frames for the 3D replay.
- [src/gui/dashboard.py](src/gui/dashboard.py) is a stdlib HTTP server with the REST API
  `GET /api/state`, `GET /api/race`, `GET|POST /api/compare`, `POST /api/control`, `POST /api/call` and
  `GET /api/export/output.csv`.
- [src/gui/static/index.html](src/gui/static/index.html) is the single-page UI: the 2D engineering
  view and the Three.js 3D race. Floors are labelled with their contract numbers (basements are
  negative), elevators with their contract ids, and floors an elevator skips are hatched in its shaft.

#### 9 · Testing strategy & pytest suite
[docs/testing_strategy.md](docs/testing_strategy.md) describes the test pyramid, the edge-case matrix,
the HIL procedure and the quality gates. Current suite: **252 tests, 251 passed, 1 skipped**.

| File | Tests | Focus |
|---|--:|---|
| `test_contract_schema.py` | 58 | Schema = CONTRACT.md, extra keys and bad types rejected at every level, both `Floors` forms, **all 8 Section 13 rules** |
| `test_dd_core.py` | 31 | Routing rule, Section 7 travel times, braking distance, marginal cost, wire protocol |
| `test_generator.py` | 23 | Profiles, metadata hints, rule 6, exact `requests.csv` format, malformed files, CLI |
| `test_allocators.py` | 21 | Candidate filtering by elevator floors, SCAN per-elevator range, DD per-elevator physics |
| `test_elevator.py` | 21 | Analytic trip timing, **time-step independence**, speed profile, boarding times, express skips |
| `test_simulator.py` | 19 | Exactly-once 3 rows per request, Section 12 timing, seeded boarding, rule 6, **DD < SCAN < FCFS** |
| `test_dashboard.py` | 14 | API, controls, `output.csv` export, example config with basement + express elevator |
| `test_bridge_hil.py` | 13 | Emulator HIL, firmware == local (byte-identical `output.csv`), fallback, circuit breaker |
| `test_sensors.py` | 13 | Speed ramp, weight, vibration, alerts, obstruction hold, stall detection |
| `test_config.py` | 12 | Runtime settings, metadata-derived defaults |
| `test_algorithm_service.py` | 11 | **No simulator/generator imports**, model updates from `ElevatorState`, JSONL runner |
| `test_contract_pipeline.py` | 9 | **Generator → simulator ↔ algorithm as separate processes** on `example.config.json`, rogue allocator caught |
| `test_race.py` | 4 | Lock-step race frames |
| `test_firmware_parity.py` | 3 | Byte-identical MicroPython copy, portability AST check, **C++ vs Python on 300+ scenarios** (needs `g++`) |

#### 10 · Time-based output CSV
See [Output format](#-output-format-contract-section-12--requirement-10).

#### 11 · ESP32 WiFi/BLE in C++ & MicroPython + HIL emulator
| Component | File(s) |
|---|---|
| MicroPython firmware (HTTP + BLE) | [esp32/micropython/esp32_allocator.py](esp32/micropython/esp32_allocator.py), [ble_server.py](esp32/micropython/ble_server.py), [config.py](esp32/micropython/config.py), [main.py](esp32/micropython/main.py), [dd_core.py](esp32/micropython/dd_core.py) (byte-identical copy) |
| Arduino C++ firmware (HTTP + BLE) | [esp32_allocator.ino](esp32/arduino/esp32_allocator/esp32_allocator.ino), [dd_core.h](esp32/arduino/esp32_allocator/dd_core.h) (1:1 port, parity-tested) |
| PC-side bridge | [src/core/esp32_bridge.py](src/core/esp32_bridge.py): `LocalBridge`, `Esp32HttpBridge`, `Esp32BleBridge`, local fallback and circuit breaker |
| HIL emulator | [tools/esp32_emulator.py](tools/esp32_emulator.py) runs the **real** MicroPython firmware module under CPython behind a TCP socket, with optional `--latency-ms` |
| C++ parity harness | [tests/cpp/dd_core_harness.cpp](tests/cpp/dd_core_harness.cpp) |
| Flashing & wiring guide | [esp32/README.md](esp32/README.md) |

Protocol: HTTP `POST /allocate` and `GET /health`; BLE Nordic UART Service (RX `6E400002-…`, TX
`6E400003-…`) with newline-framed JSON. If the board cannot join WiFi it starts its own access point
`ESP32-DD-Allocator`. Each elevator snapshot carries its own physics (`phys`), and the bridge sends only elevators
that stop at both floors, so the board's answer always satisfies rule 8. A blocked (faulted) elevator is
withheld from the board.

#### 12 · Results & conclusion
[src/benchmark.py](src/benchmark.py) regenerates every number and chart in [docs/results/](docs/results/).
[docs/results_and_conclusion.md](docs/results_and_conclusion.md) holds the full analysis, the load sweep,
HIL latency, a template for the physical-board run, and the engineering trade-offs.

</details>

---

## 📊 Benchmark results & key findings

**Setup:** [data/sim_config.json](data/sim_config.json) (floors −2…19, elevators E1–E3 serve every floor
at 1 floor/s and 0.5 floors/s², express elevator E4 serves 0 and 10–19 at 1.6 floors/s), 12 calls/min
Poisson for 30 min, drained to completion, mean of 3 seeds. Every algorithm runs through the contract
interface. Source: [docs/results/benchmark_mean.csv](docs/results/benchmark_mean.csv).

### Average total time (`DROPOFF − ASSIGN`, the optimisation objective)

| Profile | **DD** | SCAN | FCFS | DD vs SCAN | DD vs FCFS |
|---|--:|--:|--:|--:|--:|
| Up-peak | **37.23 s** | 55.57 s | 431.54 s | **−33.0 %** | −91.4 % |
| Down-peak | **41.15 s** | 49.32 s | 433.16 s | **−16.6 %** | −90.5 % |
| Lunch | **45.04 s** | 55.46 s | 369.14 s | **−18.8 %** | −87.8 % |
| Uniform | **54.84 s** | 67.51 s | 392.69 s | **−18.8 %** | −86.0 % |

### Waiting time and stops

| Profile | Avg wait DD / SCAN / FCFS (s) | P95 wait DD / SCAN (s) | Max wait DD / SCAN (s) | Stops DD / SCAN / FCFS |
|---|---|---|---|---|
| Up-peak | **16.69** / 19.82 / 416.79 | **41.62** / 71.99 (−42.2 %) | **71.05** / 162.21 (−56.2 %) | 522 / **489** / 707 |
| Down-peak | **22.49** / 23.78 / 418.41 | **52.90** / 73.49 (−28.0 %) | **86.99** / 159.74 (−45.5 %) | 517 / **484** / 705 |
| Lunch | **26.17** / 28.15 / 354.68 | **66.63** / 95.52 (−30.2 %) | **106.98** / 194.04 (−44.9 %) | 565 / **560** / 680 |
| Uniform | **33.92** / 36.03 / 378.41 | **85.71** / 122.45 (−30.0 %) | **124.18** / 258.30 (−51.9 %) | 610 / **587** / 715 |

Stop counts are means over 3 seeds, rounded.

<p align="center">
  <img src="docs/results/avg_total_by_profile.png" alt="Average total time by profile" width="49%">
  <img src="docs/results/avg_wait_by_profile.png" alt="Average waiting time by profile" width="49%">
</p>

### Load sweep (up-peak, 4 → 20 calls/min)

<p align="center">
  <img src="docs/results/load_sweep_up_peak.png" alt="Load sweep on up-peak traffic" width="70%">
</p>

DD has the lowest average total time at every load level (27.2 s at 4 calls/min, 59.4 s at 20), and
its lead over SCAN grows with load (−18 % → −55 %). FCFS saturates between 8 and 10 calls/min. Raw
data: [docs/results/load_sweep.csv](docs/results/load_sweep.csv).

### Hardware-in-the-loop latency (emulated board)

Source: [docs/results/hil_latency.json](docs/results/hil_latency.json). Lunch profile, 126 calls, local
fallback disabled.

| Allocation path | Avg | P50 | P95 | Max | Avg total time | Fallbacks |
|---|--:|--:|--:|--:|--:|--:|
| Local, in-process (same exact snapshots) | 0.127 ms | 0.115 ms | 0.215 ms | 0.431 ms | 41.254 s | 0 |
| HTTP → firmware emulator (localhost) | 4.578 ms | 1.824 ms | 22.723 ms | 26.177 ms | 41.254 s | 0 |
| HTTP → firmware emulator + 15 ms link | 20.987 ms | 18.242 ms | 36.150 ms | 42.744 ms | 41.254 s | 0 |

The avg total time is **identical** on all three paths, so the firmware made the same decision as the
PC for every call (the HIL tests check the whole `output.csv` is byte-identical). These figures
measure protocol overhead on a PC, not on a physical ESP32. The physical-board table is a template in
[results_and_conclusion.md §4.2](docs/results_and_conclusion.md).

### Key findings

1. **DD minimises the objective.** It gives the lowest average total time on all four profiles
   (−16.6 % to −33.0 % vs SCAN, −86 % to −91 % vs FCFS). The largest gain is up-peak, where grouping
   lobby passengers by destination cuts the average ride by 42.5 %.
2. **DD also waits less and tames the tail.** Its average wait is lower than SCAN's on every profile,
   its P95 wait is 28–42 % lower and its max wait 45–56 % lower.
3. **Stops.** DD makes 1–7 % more stops than SCAN, because it spreads calls over more elevators, and
   15–27 % fewer than FCFS.
4. **Energy cost.** DD travels 34–66 % more floors than SCAN for the same reason. An energy term
   (λ·Δfloors) in the cost would be the next tuning step.
5. **Predictable ETAs.** The estimator replays the executed routing rule with the contract
   kinematics, so DD's predictions are off by 4.5–8.2 s on average (`eta_mae`, mostly from the random
   boarding times). The same estimator applied to SCAN's assignments is off by 12.2–17.2 s.

---

## 🧾 Output format (contract Section 12 · Requirement #10)

The simulator and the dashboard's **Download output CSV** button write the contract `output.csv`:
the request columns plus `elevator_id`, `event` and `floor`, **three rows per request**.

```csv
request_id,time_s,src,dst,elevator_id,event,floor
R1,5.10,0,7,E1,ASSIGN,0
R2,6.50,0,2,E2,ASSIGN,0
R1,7.10,0,7,E1,PICKUP,0
```

| `event` | `time_s` | `floor` |
|---|---|---|
| `ASSIGN` | request time | `src` |
| `PICKUP` | doors finished opening at `src` | `src` |
| `DROPOFF` | doors finished opening at `dst` | `dst` |

Rows are chronological (`ASSIGN` < `PICKUP` < `DROPOFF` at equal times). Waiting time =
`PICKUP − ASSIGN`, ride time = `DROPOFF − PICKUP`, and the objective, total time = `DROPOFF − ASSIGN`.
Each run also writes `output_summary.json` with the KPIs.

---

## 📁 Repository structure

<details>
<summary><b>Show annotated directory tree</b></summary>

```text
smart-elevator/
├── README.md
├── CONTRACT.md                    ★ the shared class contract (course-wide)
├── requirements.txt               jsonschema, pytest, matplotlib (optional), bleak (optional, BLE)
├── pytest.ini
├── data/
│   ├── sim_config.json            contract SimulationConfig: floors −2…19, E1–E3 local, E4 express
│   ├── example.config.json        the contract's example config (verbatim)
│   ├── requests.csv               sample contract requests.csv (request_id,time_s,src,dst)
│   ├── output.csv                 ★ Req. #10: sample contract output.csv (ASSIGN/PICKUP/DROPOFF)
│   └── output_summary.json        KPIs of that run
├── docs/
│   ├── elevator-contract.schema.json   JSON Schema (draft 2020-12) extracted from CONTRACT.md
│   ├── optimization_problem.md    Req. #2: formal model
│   ├── HLD.md                     Req. #3: architecture, PC ↔ ESP32 data flow (Mermaid)
│   ├── LLD.md                     Req. #4: classes, state machine, interfaces, patterns
│   ├── algorithm.md               Req. #5: DD / SCAN / FCFS, complexity, parity
│   ├── testing_strategy.md        Req. #9: test pyramid, edge cases, HIL procedure
│   ├── results_and_conclusion.md  Req. #12: benchmark report and conclusions
│   └── results/
│       ├── benchmark.csv, benchmark_mean.csv   per-seed and mean KPIs
│       ├── load_sweep.csv                      up-peak 4 → 20 calls/min
│       ├── hil_latency.json                    allocation latency: local vs emulator
│       ├── avg_total_by_profile.png, avg_wait_by_profile.png, load_sweep_up_peak.png
│       └── dashboard.png, dashboard_compare.png, dashboard_esp32_fault.png
├── src/
│   ├── main.py                    ③ simulator CLI: --config --requests --algorithm --output
│   ├── benchmark.py               multi-profile benchmark, load sweep, HIL latency, charts
│   ├── algorithm/                 ② standalone allocator (no simulator/generator imports)
│   │   ├── service.py             AllocatorService: internal elevator model, Request → Response
│   │   └── __main__.py            JSON Lines runner: python -m src.algorithm
│   ├── core/
│   │   ├── contract.py            schema validation, requests.csv / output.csv I/O
│   │   ├── config.py              contract SimulationConfig (+ rules 1–8) and runtime SimConfig
│   │   ├── models.py              CallRequest, Passenger, StopEvent, AllocationResult, enums
│   │   ├── dd_core.py             ★ portable DD core (routing rule + cost model), MicroPython-safe
│   │   ├── routing.py             RoutingPolicy: CollectivePolicy / SequentialPolicy
│   │   ├── elevator.py            Elevator state machine, Section 7 kinematics, sensors, fault hold
│   │   ├── building.py            Building aggregate
│   │   ├── allocator.py           Allocator strategies: DD, SCAN, FCFS (floor filtering, fault penalty)
│   │   ├── esp32_bridge.py        HardwareBridge: Local / ESP32 HTTP / ESP32 BLE + fallback
│   │   └── metrics.py             MetricsLogger, KPIs, output.csv
│   ├── simulator/
│   │   ├── engine.py              Simulator, compare_algorithms()
│   │   ├── allocation.py          contract clients: in-process and JSON Lines subprocess
│   │   └── race.py                lock-step FCFS ‖ SCAN ‖ DD race for the 3D view
│   ├── generator/
│   │   └── request_generator.py   ① standalone generator CLI → requests.csv
│   └── gui/
│       ├── dashboard.py           stdlib HTTP server + REST API
│       └── static/index.html      2D engineering view + Three.js 3D race
├── esp32/
│   ├── README.md                  flashing, configuration, protocol, status LED
│   ├── micropython/               esp32_allocator.py, ble_server.py, dd_core.py, config.py, main.py
│   └── arduino/esp32_allocator/   esp32_allocator.ino, dd_core.h
├── tools/
│   └── esp32_emulator.py          runs the real MicroPython firmware on the PC for HIL
└── tests/
    ├── conftest.py
    ├── test_*.py                  14 test modules, 252 tests
    └── cpp/dd_core_harness.cpp    C++ parity harness
```

</details>

---

## 🚀 Quick start & usage guide

Python **3.10+** is required. The only runtime dependency is `jsonschema` (contract validation).

### 1. Install

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt    # jsonschema + pytest + matplotlib
```

### 2. Launch the web dashboard and 3D race

```bash
python -m src.gui.dashboard --open          # http://127.0.0.1:8765
```

The page opens in the **3D race view**. Use the header button to switch to the **engineering view**
(2D shafts, sensors, fault injection, CSV download).

### 3. Run the three contract modules

```bash
# ① generator: any contract config → requests.csv
python -m src.generator.request_generator --config data/example.config.json --output requests.csv --count 200

# ③ simulator: config + requests.csv → output.csv  (algorithm: dd | scan | fcfs | external)
python -m src.main --config data/example.config.json --requests requests.csv --algorithm dd --output output.csv

# ② the algorithm as a separate process the simulator talks to over JSON Lines
python -m src.main --config data/example.config.json --requests requests.csv --algorithm external \
    --allocator-cmd "python -m src.algorithm --algorithm dd" --output output.csv

# another team's allocator works the same way
python -m src.main --config their.config.json --requests their_requests.csv --algorithm external \
    --allocator-cmd "python their_allocator.py" --output output.csv

# the algorithm on its own: contract messages in, Responses out
echo '{"request_id": "R1", "time_s": 3.1, "src": 0, "dst": 7}' | python -m src.algorithm --config data/example.config.json

# DD vs SCAN vs FCFS on identical traffic (generates traffic when --requests is omitted)
python -m src.main --config data/sim_config.json --compare --profile lunch
```

### 4. Run the multi-profile benchmark

```bash
python -m src.benchmark            # 4 profiles × 3 algorithms × 3 seeds + load sweep + HIL → docs/results/
python -m src.benchmark --quick    # skip load sweep and HIL
python -m src.benchmark --config data/example.config.json   # any contract config
```

### 5. Run the ESP32 emulator and hardware bridge

```bash
# Terminal 1: run the real MicroPython firmware on the PC
python -m tools.esp32_emulator --port 8080 --latency-ms 15

# Terminal 2: let the "board" make every allocation
python -m src.main --mode ESP32 --esp32-host 127.0.0.1 --esp32-port 8080
python -m src.gui.dashboard --open --mode ESP32 --esp32-host 127.0.0.1 --esp32-port 8080

# Real board (see esp32/README.md for flashing)
python -m src.main --mode ESP32 --esp32-host 192.168.1.50
python -m src.main --mode ESP32 --transport BLE      # needs: pip install bleak
```

If the board does not answer within `timeout_sec`, the bridge falls back to local DD and marks the
request `FALLBACK`, so a run never stalls.

### 6. Run the full test suite

```bash
python -m pytest -v                # 252 tests (251 pass, 1 skipped without g++)
python -m pytest -k parity         # firmware parity only
ESP32_HOST=192.168.1.50 python -m pytest tests/test_bridge_hil.py   # HIL against a real board
```

<details>
<summary><b>Full CLI reference</b></summary>

**`python -m src.main`** (the simulator; `python -m src.simulator.engine` is the same)
```
--config CONFIG            contract SimulationConfig (default: data/sim_config.json)
--requests REQUESTS        contract requests.csv (default: generate from the config)
--algorithm {dd,scan,fcfs,external}
--allocator-cmd CMD        JSON Lines allocator for external (default: python -m src.algorithm --algorithm dd)
--output OUTPUT            output.csv (default: data/output.csv)
--summary SUMMARY          KPI JSON (default: data/output_summary.json)
--compare                  run DD, SCAN and FCFS on the same requests
--profile {uniform,up_peak,down_peak,lunch}   when generating
--rate RATE                arrivals per minute when generating
--duration DURATION        arrival window (s) when generating
--seed SEED                override the config seed
--dt DT                    tick (s), default 0.05; results do not depend on it
--mode {LOCAL,ESP32}
--transport {HTTP,BLE}
--esp32-host ESP32_HOST
--esp32-port ESP32_PORT
```

**`python -m src.algorithm`**
```
--config CONFIG            SimulationConfig (otherwise the first stdin line must be one)
--algorithm {dd,scan,fcfs}
stdin: ElevatorState / Request lines        stdout: one Response line per Request
```

**`python -m src.gui.dashboard`**
```
--config CONFIG
--host HOST                default: 127.0.0.1
--port PORT                default: 8765
--open                     open the browser
--autostart                start the simulation immediately
--mode {LOCAL,ESP32}       LOCAL or ESP32 (hardware-in-the-loop)
--transport {HTTP,BLE}
--esp32-host ESP32_HOST
--esp32-port ESP32_PORT
```

**`python -m src.benchmark`**
```
--config CONFIG
--seeds SEEDS
--quick                    skip load sweep and HIL
--duration DURATION        arrival window per run (s), default 1800
```

**`python -m tools.esp32_emulator`**
```
--host HOST
--port PORT
--latency-ms LATENCY_MS    added round-trip delay to mimic WiFi
```

**`python -m src.generator.request_generator`**
```
--config CONFIG            contract SimulationConfig (required)
--output OUTPUT            requests.csv to write (required)
--profile {uniform,up_peak,down_peak,lunch}   default: from metadata.building_type
--count COUNT              number of requests (instead of --duration)
--duration DURATION        arrival window in seconds (default 1800)
--rate RATE                arrivals per minute (default: from metadata.occupants)
--seed SEED                override the config seed
--lunch-share SHARE        lobby share of lunch traffic (default 0.5)
```

**Dashboard REST API**

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/state` | Full live state: elevators, sensors, waiting passengers, KPIs, ESP32 link |
| POST | `/api/control` | Start, pause, step, reset, speed, algorithm, profile, mode, door block/clear |
| POST | `/api/call` | Manual destination call `{src, dst}` (validated by rule 6) |
| GET / POST | `/api/compare` | Last / new FCFS vs SCAN vs DD comparison |
| GET | `/api/race?profile=&rate=&duration=&seed=&frame_dt=` | 3D race frames |
| GET | `/api/export/output.csv` | Download the live run's contract `output.csv` |

</details>

<details>
<summary><b>Extending the system</b></summary>

- **New algorithm:** subclass `Allocator`, implement `cost()`, then register it in `ALLOCATORS` (used by
  `make_allocator`); or write any program that speaks the contract over JSON Lines and run it with
  `--algorithm external --allocator-cmd ...`.
- **New routing behaviour:** subclass `RoutingPolicy` and select it in `Simulator.__init__`.
- **New transport:** subclass `_RemoteBridge` and implement `_exchange(payload) -> bytes`.
- **Changing the DD core:** edit `src/core/dd_core.py`, copy it to `esp32/micropython/`, mirror the
  change in `dd_core.h`, then run `python -m pytest -k parity`.

</details>

---

## 👥 Contributors

| | Name |
|:-:|---|
| 👤 | **Ilai Goren** |
| 👤 | **Neil** |

*Ariel University · Ex3 Smart Elevator System*
