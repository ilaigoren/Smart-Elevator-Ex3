<div align="center">

# 🛗 Smart Elevator System: Destination Dispatch

**An online elevator group controller, from the formal model to ESP32 firmware**

*Ariel University · Ex3 · Smart Elevator Allocation*

[![Python](https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white)](requirements.txt)
[![Tests](https://img.shields.io/badge/pytest-138%20passed%20%7C%201%20skipped-2ea44f?logo=pytest&logoColor=white)](docs/testing_strategy.md)
[![ESP32](https://img.shields.io/badge/ESP32-Arduino%20C%2B%2B%20%7C%20MicroPython-E7352C?logo=espressif&logoColor=white)](esp32/README.md)
[![Three.js](https://img.shields.io/badge/Three.js-3D%20visualization-000000?logo=threedotjs&logoColor=white)](src/gui/static/index.html)
[![Dependencies](https://img.shields.io/badge/core-stdlib%20only-blue)](requirements.txt)

</div>

---

## Executive summary

In a **Destination Dispatch (DD)** building, a passenger enters the **destination floor** at the
hall panel instead of pressing ▲/▼, and the controller immediately names the car to board.
This repository implements that system end to end:

- **Model.** A formal online optimisation problem: minimise each passenger's total time from call to arrival.
- **Algorithm.** A minimum-marginal-cost DD allocator. It replays each car's exact route with and
  without the new call and picks the car where the call adds the least total time.
- **Baselines.** **SCAN** (nearest car by sweep distance) and **FCFS** (shortest queue, no ride sharing).
- **Simulation.** A deterministic, time-stepped building simulator with door, transfer and
  acceleration physics, and a traffic generator with four profiles.
- **GUI.** A dependency-free web dashboard with a 2D engineering view, live cabin sensors and fault
  injection, plus a **3D Three.js race** of FCFS vs SCAN vs DD.
- **Hardware.** The same DD core runs on an **ESP32** (MicroPython *and* Arduino C++) over **WiFi or
  BLE**. A PC emulator runs the real firmware for hardware-in-the-loop (HIL) tests.
- **Verification.** **139 pytest tests: 138 pass, 1 is skipped** (C++ parity is skipped when `g++` is
  not installed).

> **Headline result.** DD gives the lowest average total time on every traffic profile:
> **−7.7 % to −27.5 % vs SCAN** and **−88 % to −93 % vs FCFS**
> (20 floors, 4 cars, 12 calls/min, mean of 3 seeds).

---

## 📸 Visual showcase

The GUI has two views. Toggle between them with the **3D race view / Engineering view** button in the header.

### 1. 2D Engineering & Live Cabin Telemetry View

![Live dashboard: four shafts, waiting passengers labelled destination·car, live KPIs](docs/results/dashboard.png)

- **Multi-car shaft monitor.** Live car positions, direction arrows, door animation, load bars and
  queued stops. Each waiting passenger is shown as `↑destination·car`, as on a real DD hall panel.
- **Live KPIs.** Average wait, average and total travel time, p95 wait, completed requests and stops made.
- **Controls.** Start, pause, single step, speed 1–100×, algorithm, traffic profile and rate, and
  **manual destination calls** (*From → To → Call*).
- **Cabin telemetry & sensors.** For each car, every tick:
  | Sensor | Meaning |
  |---|---|
  | `current_speed` | Signed encoder speed in floors/s, ramped through accel/decel |
  | `position` | Car position in floors |
  | `weight_load_kg` | Sum of passenger masses, each ~N(75, 12) kg and deterministic per request |
  | `vibration_level` | RMS m/s², rises with speed and door motion |
  | `door_obstructed` | Light-curtain fault flag |

  Derived alerts: `DOOR_OBSTRUCTED`, `OVERLOAD`, `HIGH_VIBRATION`.
- **Door-obstruction fault injection.** **Block** holds a car's doors open at its floor. Every allocator
  then adds a **10⁶ s dynamic penalty** to that car (`OBSTRUCTED_PENALTY` in
  [src/core/allocator.py](src/core/allocator.py)), so it receives no new calls unless every car is blocked.
  **Clear** releases it.

  ![ESP32 HIL mode with a door-obstruction fault on car C](docs/results/dashboard_esp32_fault.png)
  *ESP32 mode: the header shows link status, `/health` RTT and a sparkline. Car C is blocked (⚠ DOOR).*
- **Algorithm comparison.** **Compare all algorithms** replays the live run's exact calls through FCFS,
  SCAN and DD and shows per-KPI bar charts and DD's relative change.

  ![In-dashboard algorithm comparison on 380 up-peak calls](docs/results/dashboard_compare.png)
- **Unified CSV export.** **Download output CSV** returns `unified_simulation_output.csv`
  (requirement #10, see [below](#-unified-output-format-requirement-10)).

### 2. 3D Elevator Race View (Three.js)

Three glass towers stand side by side and replay the **same calls on the same clock**:

| Tower | Algorithm | Label in the HUD |
|---|---|---|
| 1 | **FCFS** | First Come, First Served |
| 2 | **SCAN** | One-Way Sweep |
| 3 | **DD** | Same Destination Together |

- **Passenger avatars** wait at the floors and ride the cars. They are coloured by destination floor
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
        CFG["sim_config.json<br/>(SimConfig, validated)"]
        GEN["Request Generator<br/>uniform · up_peak · down_peak · lunch"]
        CSVIN["requests.csv<br/>time,src,target"]
        MAN["Manual call<br/>(GUI / POST /api/call)"]
    end

    subgraph Simulation["Discrete-event / time-stepped Simulator"]
        SIM["Simulator<br/>src/simulator/engine.py"]
        BLD["Building + Elevators<br/>state machine, physics, sensors"]
        RACE["Race runner<br/>FCFS ‖ SCAN ‖ DD lock-step"]
    end

    subgraph Allocation["Allocation engines (Strategy)"]
        DD["DD: min marginal cost<br/>dd_core.py"]
        SCAN["SCAN: sweep distance"]
        FCFS["FCFS: shortest queue"]
    end

    subgraph Bridge["HardwareBridge"]
        LOC["LocalBridge"]
        HTTP["Esp32HttpBridge<br/>WiFi · POST /allocate"]
        BLE["Esp32BleBridge<br/>Nordic UART"]
    end

    subgraph HW["ESP32 or PC emulator"]
        FW["Firmware: same DD core<br/>MicroPython / Arduino C++"]
    end

    subgraph Outputs
        MET["MetricsLogger"]
        UNI["unified_simulation_output.csv"]
        LOGS["output_log.csv · output_requests.csv<br/>output_summary.json"]
        GUI["Web Dashboard<br/>2D telemetry + 3D race"]
    end

    CFG --> GEN --> CSVIN --> SIM
    CFG --> SIM
    MAN --> SIM
    SIM <--> BLD
    SIM -- "call + car snapshots" --> LOC & HTTP & BLE
    LOC --> DD & SCAN & FCFS
    HTTP <-->|"JSON over WiFi"| FW
    BLE <-->|"newline-framed JSON"| FW
    HTTP -. "timeout → FALLBACK" .-> LOC
    BLE -. "timeout → FALLBACK" .-> LOC
    SIM --> MET --> UNI & LOGS
    SIM --> RACE
    SIM -- "/api/state" --> GUI
    RACE -- "/api/race" --> GUI
    MET -- "/api/export/unified.csv" --> GUI
```

Every allocator and the firmware receive the **same wire-format snapshot** of every car, so a strategy
runs locally or on the board with no change to the simulator. The board is stateless: each request
carries the full state. Full diagrams are in [docs/HLD.md](docs/HLD.md) (components, runtime sequence,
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
| 6 | JSON simulation config | [data/sim_config.json](data/sim_config.json), [src/core/config.py](src/core/config.py) | ✅ |
| 7 | Time-based request generator & traffic profiles | [src/generator/request_generator.py](src/generator/request_generator.py), `data/requests_*.csv` | ✅ |
| 8 | Full simulation & 2D/3D GUI | [src/simulator/engine.py](src/simulator/engine.py), [src/simulator/race.py](src/simulator/race.py), [src/gui/dashboard.py](src/gui/dashboard.py), [src/gui/static/index.html](src/gui/static/index.html) | ✅ |
| 9 | Testing strategy & pytest suite | [docs/testing_strategy.md](docs/testing_strategy.md), [tests/](tests/) | ✅ |
| 10 | Unified time-based + stop-log CSV output | [src/core/metrics.py](src/core/metrics.py), [data/unified_simulation_output.csv](data/unified_simulation_output.csv) | ✅ |
| 11 | ESP32 WiFi/BLE in C++ & MicroPython + HIL emulator | [esp32/](esp32/), [src/core/esp32_bridge.py](src/core/esp32_bridge.py), [tools/esp32_emulator.py](tools/esp32_emulator.py) | ✅ |
| 12 | Results & conclusion | [docs/results_and_conclusion.md](docs/results_and_conclusion.md), [docs/results/](docs/results/), [src/benchmark.py](src/benchmark.py) | ✅ |

<details>
<summary><b>Step-by-step details for each requirement</b></summary>

#### 1 · Repository structure
The code is split into packages by concern: `src/core` (domain), `src/simulator`, `src/generator`,
`src/gui`, `esp32/` firmware, `tools/` emulator, `tests/`, `docs/` and `data/` (config, sample traffic and
sample outputs). See the [annotated tree](#-repository-structure).

#### 2 · Optimisation problem formulation
[docs/optimization_problem.md](docs/optimization_problem.md) defines the setting, the physical
parameters, the per-car state variables, the decision variables, the objective (minimise Σ total time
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
  - **Cost model:** `simulate()` → `marginal_cost()` → `choose_elevator()`. For each car *k* it computes
    Δₖ = cost(route + new call) − cost(route). The new passenger's journey plus the delay imposed on
    existing riders gives `argmin Δₖ`, with ties going to the lowest id.
  - It is MicroPython-safe: no `typing`, `dataclasses` or `enum`, only plain `dict`/`list`. An AST
    test enforces this.
- [src/core/allocator.py](src/core/allocator.py) defines `Allocator` (ABC) and three strategies:
  `DestinationDispatchAllocator`, `ScanAllocator` and `FCFSAllocator`. It also applies the
  door-fault penalty.
- [src/core/routing.py](src/core/routing.py) defines `CollectivePolicy` (DD, SCAN) and
  `SequentialPolicy` (FCFS, no ride sharing).
- Complexity and the reasoning behind the design are in [docs/algorithm.md](docs/algorithm.md).

#### 6 · JSON simulation config
[data/sim_config.json](data/sim_config.json) is loaded into a typed, validated `SimConfig`
([src/core/config.py](src/core/config.py)). Unknown keys or invalid values raise `ConfigError` naming the
offending key, and CLI overrides are re-validated.

| Section | Keys |
|---|---|
| `building` | `min_floor`, `max_floor`, `num_elevators`, `lobby_floor` |
| `elevator` | `capacity`, `speed_floors_per_sec`, `door_open_time`, `door_close_time`, `passenger_transfer_time`, `accel_decel_delay` |
| `simulation` | `duration_sec`, `time_step_sec`, `drain`, `max_drain_sec`, `allocation_mode` (`LOCAL` \| `ESP32`), `algorithm` (`DD` \| `SCAN` \| `FCFS`), `random_seed` |
| `traffic` | `profile` (`uniform` \| `up_peak` \| `down_peak` \| `lunch`), `arrival_rate_per_min`, `lunch_lobby_share` |
| `esp32` | `transport` (`HTTP` \| `BLE`), `host`, `port`, `timeout_sec`, `fallback_to_local`, `ble_device_name` |
| `output` | `requests_csv`, `stop_log_csv`, `assignments_csv`, `summary_json`, `unified_csv` |

#### 7 · Time-based request generator & traffic profiles
[src/generator/request_generator.py](src/generator/request_generator.py) (`RequestGenerator`) produces
Poisson arrivals as time-sorted `time,src,target` lists in CSV or JSON:

| Profile | Mix |
|---|---|
| `uniform` | Random origin and destination |
| `up_peak` | 85 % lobby → upper floors, 10 % inter-floor, 5 % upper → lobby |
| `down_peak` | Mirror image of up-peak |
| `lunch` | `lunch_lobby_share` (0.5) of trips touch the lobby, half down and half up. The rest are inter-floor |

Sample files: `data/requests_{uniform,up_peak,down_peak,lunch}.csv`.

#### 8 · Full simulation & 2D/3D GUI
- [src/simulator/engine.py](src/simulator/engine.py) runs `Simulator` with a 50 ms step. Calls are
  dispatched online, never before their time `t`, and the run drains until every passenger is
  delivered. `compare_algorithms()` replays one call list through all three algorithms.
- [src/core/elevator.py](src/core/elevator.py) is the per-car state machine with door, transfer and
  acceleration physics, the sensors and the obstruction hold.
- [src/simulator/race.py](src/simulator/race.py) runs three simulators in lock-step and records compact
  frames for the 3D replay.
- [src/gui/dashboard.py](src/gui/dashboard.py) is a stdlib HTTP server with the REST API
  `GET /api/state`, `GET /api/race`, `GET|POST /api/compare`, `POST /api/control`, `POST /api/call` and
  `GET /api/export/unified.csv`.
- [src/gui/static/index.html](src/gui/static/index.html) is the single-page UI: the 2D engineering
  view and the Three.js 3D race.

#### 9 · Testing strategy & pytest suite
[docs/testing_strategy.md](docs/testing_strategy.md) describes the test pyramid, the edge-case matrix,
the HIL procedure and the quality gates. Current suite: **139 tests, 138 passed, 1 skipped**.

| File | Tests | Focus |
|---|--:|---|
| `test_dd_core.py` | 23 | Routing rule, exact route timing, marginal cost, tie-break, wire protocol |
| `test_config.py` | 16 | Validation, unknown keys, overrides, JSON round-trip |
| `test_simulator.py` | 16 | Exactly-once pickup/drop-off, capacity, causality, determinism, **DD < SCAN < FCFS** guard |
| `test_allocators.py` | 13 | Factory, FCFS queueing, SCAN sweep distance, DD argmin |
| `test_dashboard.py` | 13 | Page, `/api/state` schema, controls, manual calls, invalid input → 400 |
| `test_generator.py` | 13 | Profiles, Poisson rate, lobby shares, seeds, CSV/JSON round-trip |
| `test_sensors.py` | 12 | Speed ramp, weight, vibration, alerts, obstruction hold and penalty |
| `test_bridge_hil.py` | 11 | Emulator HIL, remote == local, fallback, circuit breaker, HTTP routes, BLE framing |
| `test_elevator.py` | 10 | Analytic trip timing, capacity, boundary floors, no wrong-way boarding |
| `test_unified_output.py` | 6 | Unified CSV schema, ordering, input reproduction |
| `test_race.py` | 3 | Lock-step race frames |
| `test_firmware_parity.py` | 3 | Byte-identical MicroPython copy, portability AST check, **C++ vs Python on 300+ scenarios** (needs `g++`) |

#### 10 · Unified time-based + stop-log CSV output
See [Unified output format](#-unified-output-format-requirement-10).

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
`ESP32-DD-Allocator`. A blocked (faulted) car is withheld from the board, so the wire format is unchanged.

#### 12 · Results & conclusion
[src/benchmark.py](src/benchmark.py) regenerates every number and chart in [docs/results/](docs/results/).
[docs/results_and_conclusion.md](docs/results_and_conclusion.md) holds the full analysis, the load sweep,
HIL latency, a template for the physical-board run, and the engineering trade-offs.

</details>

---

## 📊 Benchmark results & key findings

**Setup:** floors 0–19, 4 cars, capacity 12, 1 floor/s, 12 calls/min Poisson for 30 min (drained to
completion), mean of 3 seeds. Source: [docs/results/benchmark_mean.csv](docs/results/benchmark_mean.csv).

### Average total time (call → arrival, the optimisation objective)

| Profile | **DD** | SCAN | FCFS | DD vs SCAN | DD vs FCFS |
|---|--:|--:|--:|--:|--:|
| Up-peak | **40.99 s** | 56.53 s | 591.94 s | **−27.5 %** | −93.1 % |
| Down-peak | **43.37 s** | 53.03 s | 603.15 s | **−18.2 %** | −92.8 % |
| Lunch | **42.74 s** | 46.30 s | 449.36 s | **−7.7 %** | −90.5 % |
| Uniform | **43.03 s** | 48.19 s | 358.00 s | **−10.7 %** | −88.0 % |

### Waiting time and stops

| Profile | Avg wait DD / SCAN / FCFS (s) | P95 wait DD / SCAN (s) | Max wait DD / SCAN (s) | Stops DD / SCAN / FCFS |
|---|---|---|---|---|
| Up-peak | 18.02 / **15.83** / 575.65 | **37.50** / 48.62 (−22.9 %) | **61.94** / 131.23 (−52.8 %) | **494** / 504 / 718 |
| Down-peak | 21.28 / **20.66** / 586.86 | **46.06** / 55.01 (−16.3 %) | **74.91** / 149.51 (−49.9 %) | 499 / **496** / 718 |
| Lunch | 23.24 / **20.28** / 434.41 | **54.31** / 59.57 (−8.8 %) | **108.32** / 153.28 (−29.3 %) | **584** / 596 / 711 |
| Uniform | 25.02 / **23.29** / 344.22 | **58.47** / 63.28 (−7.6 %) | **92.67** / 139.68 (−33.7 %) | **611** / 632 / 710 |

Stop counts are means over 3 seeds, rounded.

<p align="center">
  <img src="docs/results/avg_total_by_profile.png" alt="Average total time by profile" width="49%">
  <img src="docs/results/avg_wait_by_profile.png" alt="Average waiting time by profile" width="49%">
</p>

### Load sweep (up-peak, 4 → 20 calls/min)

<p align="center">
  <img src="docs/results/load_sweep_up_peak.png" alt="Load sweep on up-peak traffic" width="70%">
</p>

DD has the lowest average total time at every load level. Its lead over SCAN grows as cars get busier.
FCFS saturates between 6 and 8 calls/min. Raw data: [docs/results/load_sweep.csv](docs/results/load_sweep.csv).

### Hardware-in-the-loop latency (emulated board)

Source: [docs/results/hil_latency.json](docs/results/hil_latency.json). Lunch profile, 131 calls, local
fallback disabled.

| Allocation path | Avg | P50 | P95 | Max | Avg total time | Fallbacks |
|---|--:|--:|--:|--:|--:|--:|
| Local, in-process | 0.150 ms | 0.128 ms | 0.280 ms | 0.456 ms | 41.799 s | 0 |
| HTTP → firmware emulator (localhost) | 3.437 ms | 1.739 ms | 14.987 ms | 23.110 ms | 41.799 s | 0 |
| HTTP → firmware emulator + 15 ms link | 21.616 ms | 18.060 ms | 32.464 ms | 40.539 ms | 41.799 s | 0 |

The avg total time is **identical** on all three paths, so the firmware made the same decision as the
PC for every call. These figures measure protocol overhead on a PC, not on a physical ESP32. The
physical-board table is a template in
[results_and_conclusion.md §4.2](docs/results_and_conclusion.md).

### Key findings

1. **DD minimises the objective.** It gives the lowest average total time on all four profiles
   (−7.7 % to −27.5 % vs SCAN, about −90 % vs FCFS). The largest gain is up-peak, where grouping
   lobby passengers by destination cuts average ride time by 43.6 %.
2. **DD tames the tail.** Its P95 wait is 7.6–22.9 % lower and its max wait 29–53 % lower than SCAN's,
   so far fewer passengers are left waiting a long time.
3. **DD's average wait is slightly higher than SCAN's**, by 0.6–3.0 s. DD sometimes sends a farther car
   that already stops at the passenger's floors instead of the nearest one. This trade buys a much
   shorter ride.
4. **Stops.** DD makes 2–3 % fewer stops than SCAN on up-peak, lunch and uniform traffic, and 0.7 % more
   on down-peak. It makes **14–31 % fewer stops than FCFS** on every profile.
5. **Energy cost.** DD travels 27–73 % more floors than SCAN because more cars share the work. An
   energy term (λ·Δfloors) in the cost would be the next tuning step.
6. **Predictable ETAs.** The estimator replays the executed routing rule, so DD's arrival predictions
   are off by 4.5–5.9 s on average (`eta_mae`). The same estimator applied to SCAN's assignments is off
   by 10.2–16.0 s.

---

## 🧾 Unified output format (Requirement #10)

`python -m src.main run` and the dashboard's **Download output CSV** both write
[data/unified_simulation_output.csv](data/unified_simulation_output.csv). It holds the input requests
and every stop event in one file, ordered by `timestamp`:

```csv
event_type,time,src,target,elevator_id,timestamp,floor,action,request_id,wait_time,total_time
REQUEST,5.100,0,9,0,5.100,,,0,,
REQUEST,6.500,0,4,1,6.500,,,1,,
STOP,,,,0,8.100,0,PICKUP,0,3.000,
```

- `REQUEST` rows contain the input `time,src,target` plus the allocated `elevator_id`. Filtering on
  `event_type == REQUEST` reproduces the input file exactly.
- `STOP` rows (`PICKUP` / `DROPOFF`) are interleaved by time. When timestamps are equal, a REQUEST comes
  before STOPs.
- Each run also writes `output_log.csv` (stop log), `output_requests.csv` (allocation, predicted ETA,
  `LOCAL`/`ESP32`/`FALLBACK` source, latency) and `output_summary.json` (KPIs).

---

## 📁 Repository structure

<details>
<summary><b>Show annotated directory tree</b></summary>

```text
smart-elevator/
├── README.md
├── requirements.txt               pytest, matplotlib (optional), bleak (optional, BLE)
├── pytest.ini
├── data/
│   ├── sim_config.json            simulation parameters (building, physics, mode, algorithm, traffic, ESP32, outputs)
│   ├── requests.csv               request list used by the last run (time,src,target)
│   ├── requests_<profile>.csv     sample traffic: uniform, up_peak, down_peak, lunch
│   ├── output_log.csv             stop-by-stop log
│   ├── output_requests.csv        requests + elevator_id, pickup/dropoff, predicted ETA, source, latency
│   ├── output_summary.json        KPIs of the last run
│   └── unified_simulation_output.csv   ★ Req. #10: REQUEST rows + interleaved STOP events
├── docs/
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
│   ├── main.py                    CLI: run / compare
│   ├── benchmark.py               multi-profile benchmark, load sweep, HIL latency, charts
│   ├── core/
│   │   ├── config.py              typed and validated SimConfig
│   │   ├── models.py              CallRequest, Passenger, StopEvent, AllocationResult, enums
│   │   ├── dd_core.py             ★ portable DD core (routing rule + cost model), MicroPython-safe
│   │   ├── routing.py             RoutingPolicy: CollectivePolicy / SequentialPolicy
│   │   ├── elevator.py            Elevator state machine, physics, cabin sensors, fault hold
│   │   ├── building.py            Building aggregate
│   │   ├── allocator.py           Allocator strategies: DD, SCAN, FCFS + fault penalty
│   │   ├── esp32_bridge.py        HardwareBridge: Local / ESP32 HTTP / ESP32 BLE + fallback
│   │   └── metrics.py             MetricsLogger, CSV/JSON export, unified output
│   ├── simulator/
│   │   ├── engine.py              time-stepped Simulator, compare_algorithms()
│   │   └── race.py                lock-step FCFS ‖ SCAN ‖ DD race for the 3D view
│   ├── generator/
│   │   └── request_generator.py   traffic profiles + request file I/O (CLI)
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
    ├── test_*.py                  12 test modules, 139 tests
    └── cpp/dd_core_harness.cpp    C++ parity harness
```

</details>

---

## 🚀 Quick start & usage guide

Python **3.10+** is required. The core, simulator, generator and GUI use only the standard library.

### 1. Install

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt    # pytest + matplotlib
```

### 2. Launch the web dashboard and 3D race

```bash
python -m src.gui.dashboard --open          # http://127.0.0.1:8765
```

The page opens in the **3D race view**. Use the header button to switch to the **engineering view**
(2D shafts, sensors, fault injection, CSV download).

### 3. Run CLI simulations and generate the unified CSV

```bash
python -m src.main run                                   # uses data/sim_config.json → data/output_*.csv + unified CSV
python -m src.main run --profile lunch --algorithm SCAN  # override profile / algorithm
python -m src.main compare --profile up_peak             # DD vs SCAN vs FCFS on identical traffic
```

`src.main` always takes a subcommand: `run` or `compare`.

### 4. Run the multi-profile benchmark

```bash
python -m src.benchmark            # 4 profiles × 3 algorithms × 3 seeds + load sweep + HIL → docs/results/
python -m src.benchmark --quick    # skip load sweep and HIL
```

### 5. Run the ESP32 emulator and hardware bridge

```bash
# Terminal 1: run the real MicroPython firmware on the PC
python -m tools.esp32_emulator --port 8080 --latency-ms 15

# Terminal 2: let the "board" make every allocation
python -m src.main run --mode ESP32 --esp32-host 127.0.0.1 --esp32-port 8080
python -m src.gui.dashboard --open --mode ESP32 --esp32-host 127.0.0.1 --esp32-port 8080

# Real board (see esp32/README.md for flashing)
python -m src.main run --mode ESP32 --esp32-host 192.168.1.50
python -m src.main run --mode ESP32 --transport BLE      # needs: pip install bleak
```

If the board does not answer within `timeout_sec`, the bridge falls back to local DD and marks the
request `FALLBACK`, so a run never stalls.

### 6. Run the full test suite

```bash
python -m pytest                   # 139 tests (138 pass, 1 skipped without g++)
python -m pytest -k parity         # firmware parity only
ESP32_HOST=192.168.1.50 python -m pytest tests/test_bridge_hil.py   # HIL against a real board
```

<details>
<summary><b>Full CLI reference</b></summary>

**`python -m src.main run`**
```
--config CONFIG            default: data/sim_config.json
--requests REQUESTS        CSV/JSON request file (default: generate from config)
--profile {uniform,up_peak,down_peak,lunch}
--rate RATE                arrivals per minute
--duration DURATION        seconds
--seed SEED
--algorithm {DD,SCAN,FCFS}
--mode {LOCAL,ESP32}
--transport {HTTP,BLE}
--esp32-host ESP32_HOST
--esp32-port ESP32_PORT
```

**`python -m src.main compare`**: the same as `run` without `--algorithm`, `--mode`, `--transport`
and `--esp32-*`.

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
```

**`python -m tools.esp32_emulator`**
```
--host HOST
--port PORT
--latency-ms LATENCY_MS    added round-trip delay to mimic WiFi
```

**`python -m src.generator.request_generator`**
```
--config CONFIG
--profile {uniform,up_peak,down_peak,lunch}
--rate RATE                arrivals per minute (overrides config)
--duration DURATION        seconds (overrides config)
--seed SEED
--out OUT                  output .csv or .json
--all                      write data/requests_<profile>.csv for every profile
```

**Dashboard REST API**

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/state` | Full live state: cars, sensors, waiting passengers, KPIs, ESP32 link |
| POST | `/api/control` | Start, pause, step, reset, speed, algorithm, profile, mode, door block/clear |
| POST | `/api/call` | Manual destination call `{src, target}` |
| GET / POST | `/api/compare` | Last / new FCFS vs SCAN vs DD comparison |
| GET | `/api/race?profile=&rate=&duration=&seed=&frame_dt=` | 3D race frames |
| GET | `/api/export/unified.csv` | Download the unified output |

</details>

<details>
<summary><b>Extending the system</b></summary>

- **New algorithm:** subclass `Allocator`, implement `costs()`, then register it in `ALLOCATORS` (used by `make_allocator`).
- **New routing behaviour:** subclass `RoutingPolicy` and set it as the allocator's `routing_policy`.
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
