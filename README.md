# Smart Elevator Allocation System: Destination Dispatch

An end-to-end, object-oriented elevator group controller. Passengers key in their
**destination** at a hall panel, and the system assigns a car **online**, in real time, to
minimise each passenger's total time from call to arrival. It includes:

* a **formal optimisation model**, plus HLD and LLD design documents with Mermaid diagrams,
* a **Destination Dispatch (minimum marginal cost)** allocator and two baselines, **SCAN** and **FCFS**,
* a deterministic **building simulator** with door, transfer and acceleration physics,
* a **traffic generator** (uniform, up-peak, down-peak, lunch),
* a **3D elevator race** (Three.js): FCFS, SCAN and DD replay the same calls side by side in glass towers,
  with a live HUD, playback/scrubbing and camera presets (`/api/race`),
* a live **web GUI** with no dependencies: cabin sensor telemetry, door-fault injection, an in-browser
  **FCFS vs SCAN vs DD race**, unified CSV download and an ESP32 link/RTT indicator,
* **ESP32 firmware** (MicroPython *and* Arduino C++) running the same algorithm over **WiFi or BLE**,
* **139 pytest tests**, including C++/Python parity and hardware-in-the-loop via an emulator,
* reproducible **benchmarks** and a results report.

![Dashboard](docs/results/dashboard.png)

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt                        # pytest + matplotlib (core needs nothing)

python -m src.main compare --profile up_peak           # DD vs SCAN vs FCFS on the same traffic
python -m src.main run                                 # one run with data/sim_config.json → data/output_*.csv
python -m src.gui.dashboard --open                     # live GUI at http://127.0.0.1:8765
python tools/esp32_emulator.py --port 8080 &           # (optional) firmware emulator for HIL
python -m src.gui.dashboard --mode ESP32 --esp32-host 127.0.0.1 --esp32-port 8080   # GUI driven by the ESP32
python -m pytest                                       # full test suite (~5 s)
python -m src.benchmark                                # regenerate docs/results (~25 s)
```

Python 3.10+ is required. The core, simulator, generator and GUI use only the standard library.

## Headline result (20 floors, 4 cars, 12 calls/min, mean of 3 seeds)

| Profile | DD avg total (s) | SCAN | FCFS | DD vs SCAN |
|---|---:|---:|---:|---:|
| Up-peak | **41.0** | 56.5 | 591.9 | −27.5 % |
| Down-peak | **43.4** | 53.0 | 603.2 | −18.2 % |
| Lunch | **42.7** | 46.3 | 449.4 | −7.7 % |
| Uniform | **43.0** | 48.2 | 358.0 | −10.7 % |

Full analysis, including the trade-offs, is in [`docs/results_and_conclusion.md`](docs/results_and_conclusion.md).

## Repository layout

```
├── data/
│   ├── sim_config.json            simulation parameters (building, physics, mode, algorithm, traffic, ESP32)
│   ├── requests_<profile>.csv     sample traffic (time,src,target)
│   ├── output_log.csv             stop-by-stop log (timestamp,elevator_id,floor,action,request_id,wait_time,total_time)
│   ├── output_requests.csv        requests enriched with elevator_id, pickup/dropoff, predicted ETA, latency
│   ├── output_summary.json        KPIs of the last run
│   └── unified_simulation_output.csv  Req. #10: requests (time,src,target,elevator_id) + interleaved STOP events
├── docs/
│   ├── optimization_problem.md    formal model: state, decisions, objective, constraints
│   ├── HLD.md                     architecture, data flow PC ↔ ESP32 (Mermaid)
│   ├── LLD.md                     class diagram, state machine, interfaces, patterns
│   ├── algorithm.md               DD / SCAN / FCFS algorithms, complexity, parity
│   ├── testing_strategy.md        unit / integration / edge / HIL strategy
│   ├── results_and_conclusion.md  benchmark report + HIL template
│   └── results/                   CSVs, charts, latency JSON, GUI screenshot
├── src/
│   ├── core/
│   │   ├── config.py              typed + validated SimConfig
│   │   ├── models.py              CallRequest, Passenger, StopEvent, enums
│   │   ├── dd_core.py             ★ portable DD core (routing rule + cost model), MicroPython-safe
│   │   ├── routing.py             RoutingPolicy: Collective / Sequential
│   │   ├── elevator.py            Elevator state machine & physics
│   │   ├── building.py            Building aggregate
│   │   ├── allocator.py           Allocator strategies: DD, SCAN, FCFS
│   │   ├── esp32_bridge.py        HardwareBridge: Local / ESP32 HTTP / ESP32 BLE (+ fallback)
│   │   └── metrics.py             MetricsLogger + CSV/JSON export
│   ├── simulator/engine.py        time-stepped Simulator
│   ├── generator/request_generator.py   request format + traffic profiles (CLI)
│   ├── gui/dashboard.py + static/index.html   live web dashboard
│   ├── main.py                    CLI: run / compare
│   └── benchmark.py               benchmark + charts + HIL latency
├── esp32/
│   ├── micropython/               esp32_allocator.py, ble_server.py, dd_core.py, config.py, main.py
│   ├── arduino/esp32_allocator/   esp32_allocator.ino, dd_core.h
│   └── README.md                  flashing & wiring
├── tools/esp32_emulator.py        runs the real MicroPython firmware on the PC for HIL tests
└── tests/                         pytest suite (+ cpp/dd_core_harness.cpp)
```

## Configuration

`data/sim_config.json` is validated on load. Errors name the offending key.

| Section | Keys |
|---|---|
| `building` | `min_floor`, `max_floor`, `num_elevators`, `lobby_floor` |
| `elevator` | `capacity`, `speed_floors_per_sec`, `door_open_time`, `door_close_time`, `passenger_transfer_time`, `accel_decel_delay` |
| `simulation` | `duration_sec`, `time_step_sec`, `drain`, `max_drain_sec`, `allocation_mode` (`LOCAL` \| `ESP32`), `algorithm` (`DD` \| `SCAN` \| `FCFS`), `random_seed` |
| `traffic` | `profile` (`uniform` \| `up_peak` \| `down_peak` \| `lunch`), `arrival_rate_per_min`, `lunch_lobby_share` |
| `esp32` | `transport` (`HTTP` \| `BLE`), `host`, `port`, `timeout_sec`, `fallback_to_local`, `ble_device_name` |
| `output` | paths of the request file, stop log, assignments and summary |

## Requests in, logs out

```bash
python -m src.generator.request_generator --profile lunch --rate 15 --out data/my_requests.csv
python -m src.generator.request_generator --all                     # data/requests_<profile>.csv
python -m src.main run --requests data/my_requests.csv --algorithm DD
```

Input (`time,src,target`):
```
time,src,target
5.10,0,9
6.50,0,4
```
Stop log (`data/output_log.csv`):
```
timestamp,elevator_id,floor,action,request_id,wait_time,total_time
8.100,0,0,PICKUP,0,3.000,
24.100,0,9,DROPOFF,0,3.000,19.000
```

## The GUI

`python -m src.gui.dashboard --open` shows:

* shafts with live car positions, direction arrows, door animation, load bars and queued stops,
* passengers waiting at each floor, labelled with their destination and assigned car (as on a real DD panel),
* live metrics: average wait, average and total travel time, p95 wait, completed requests, stops,
* controls for start, pause, single step, speed (1–100×), algorithm, traffic profile and rate, plus **manual destination calls**.

## ESP32 hardware-in-the-loop

```bash
# no board: run the real firmware code in the emulator
python tools/esp32_emulator.py --port 8080
python -m src.main run --mode ESP32 --esp32-host 127.0.0.1 --esp32-port 8080

# real board (see esp32/README.md for flashing)
python -m src.main run --mode ESP32 --esp32-host 192.168.1.50
```

If the board does not answer in time, the bridge falls back to local DD and marks the
request `FALLBACK` in `output_requests.csv`, so a demo never stalls.

## Extending

* **New algorithm:** subclass `Allocator`, implement `costs()`, register it in `ALLOCATORS`.
* **New routing behaviour:** subclass `RoutingPolicy` and set it as the allocator's `routing_policy`.
* **New transport:** subclass `_RemoteBridge` and implement `_exchange(payload) -> bytes`.
* **Changing the DD core:** edit `src/core/dd_core.py`, copy it to `esp32/micropython/`, mirror the change in `dd_core.h`, then run `pytest -k parity`.
