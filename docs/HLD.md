# High-Level Design (HLD)

## 1. Goals and drivers

| Driver | Design response |
|---|---|
| Swap algorithms without touching the simulator | **Strategy pattern**: `Allocator` (who serves) + `RoutingPolicy` (in what order) |
| Run allocation on the PC **or** on an ESP32 | Allocators consume a **JSON wire snapshot**; a `HardwareBridge` hides the transport |
| "Exact same logic" on PC and firmware | One portable module, `dd_core.py`, is copied byte-for-byte to MicroPython and ported 1:1 to C++; tests enforce parity |
| Predictions that match reality | The DD estimator replays the **same** routing rule (`next_stop`/`service_stop`) the simulator executes |
| Reproducible experiments | Seeded generator, deterministic time-stepped engine, config in one JSON file |
| No-hassle GUI | Standard library HTTP server + one HTML/JS page. No framework to install |

## 2. Component view

```mermaid
flowchart LR
    subgraph Config
        CFG[sim_config.json] --> SC[SimConfig]
    end
    subgraph Generator
        RG[RequestGenerator<br/>uniform · up/down-peak · lunch] --> RF[(requests.csv / .json)]
    end
    subgraph Simulator
        SIM[Simulator<br/>clock · dispatch] --> BLD[Building]
        BLD --> EL[Elevator ×K<br/>state machine]
        EL --> RP[RoutingPolicy<br/>Collective / Sequential]
        SIM --> ML[MetricsLogger]
    end
    subgraph Allocation
        HB{{HardwareBridge}}
        HB --> LB[LocalBridge] --> AL[Allocator<br/>DD · SCAN · FCFS]
        HB --> HTTP[Esp32HttpBridge]
        HB --> BLE[Esp32BleBridge]
        AL --> DDC[dd_core.py]
        RP --> DDC
    end
    subgraph ESP32["ESP32 firmware"]
        FW[esp32_allocator<br/>HTTP + BLE server] --> DDC2[dd_core.py / dd_core.h]
    end
    SC --> SIM
    RF --> SIM
    SIM -- "request + snapshots" --> HB
    HTTP -- "WiFi: POST /allocate" --> FW
    BLE -- "BLE: Nordic UART" --> FW
    ML --> OUT[(output_log.csv<br/>output_requests.csv<br/>summary.json)]
    SIM --> GUI[Web dashboard<br/>/api/state · /api/control · /api/call]
```

### Responsibilities

| Component | Responsibility | Knows nothing about |
|---|---|---|
| **Request Generator** (`src/generator`) | Defines the request file format and produces seeded traffic per profile | elevators, algorithms |
| **Simulation Engine** (`src/simulator`) | Owns the clock. Dispatches each call when it arrives, steps car physics, records metrics | *how* a car is chosen |
| **Building / Elevator** (`src/core`) | Physics state machine, doors, boarding and alighting, capacity invariant | other cars, allocation |
| **Routing Policy** (`src/core/routing.py`) | Order in which one car visits its stops | which car got the request |
| **Allocation Strategy** (`src/core/allocator.py`) | Pick a car from wire snapshots | the simulator, transport |
| **Hardware Bridge** (`src/core/esp32_bridge.py`) | Local or remote allocation, timeouts, fallback, latency measurement | algorithm internals |
| **ESP32 firmware** (`esp32/`) | Serve DD allocation over WiFi/BLE | the simulator |
| **GUI** (`src/gui`) | Drive a live session, visualise, inject manual calls | algorithm internals |
| **MetricsLogger** (`src/core/metrics.py`) | Passenger lifecycles, stop log, KPIs, CSV/JSON export | physics |

## 3. Runtime flow of one destination call

```mermaid
sequenceDiagram
    autonumber
    participant G as Request stream
    participant S as Simulator
    participant B as Building
    participant H as HardwareBridge
    participant A as Allocator (PC or ESP32)
    participant E as Elevator k
    participant M as MetricsLogger
    G->>S: r=(t, src, target) when sim time ≥ t
    S->>B: snapshots()
    B-->>S: [σ1..σK] (JSON-ready)
    S->>H: allocate(r, σ)
    H->>A: local call or HTTP/BLE JSON
    A-->>H: elevator_id k, costs[]
    H-->>S: AllocationResult(k, latency, source)
    S->>E: assign(passenger)
    S->>M: on_request / on_allocation
    loop every Δt
        S->>B: step(now, Δt)
        E->>E: next_stop() → move → stop → doors
        E-->>M: StopEvent(PICKUP/DROPOFF)
    end
```

## 4. PC ↔ ESP32 data flow

```mermaid
flowchart TB
    subgraph PC
        S[Simulator] -->|CallRequest + K snapshots| BR[Esp32HttpBridge / Esp32BleBridge]
        BR -->|on timeout / error| FB[Local DD fallback]
    end
    subgraph Link
        W[WiFi · HTTP/1.1<br/>POST /allocate<br/>JSON body]
        L[BLE · NUS GATT<br/>RX write / TX notify<br/>JSON + '\n', MTU-sized chunks]
    end
    subgraph ESP32
        P[Protocol layer<br/>handle_http / handle_line] --> D[dd_core.choose_elevator]
        D --> P
    end
    BR --> W --> P
    BR --> L --> P
    P -->|elevator_id, costs, compute_us| BR
```

**Wire payload** (identical for both transports):

```json
{
  "req": {"id": "R17", "src": 0, "dst": 12},
  "elevators": [
    {"id": 0, "pos": 7.35, "dir": 1, "moving": true, "v": 1.0, "busy": 0.0, "cap": 12,
     "riders": [9, 14], "waiting": [[11, 3]],
     "phys": {"vmax": 1.0, "acc": 0.5, "door_open": 2.0, "door_close": 2.0, "board": 1.0}}
  ]
}
```

Only the cars whose contract `floors` contain both `src` and `dst` are sent, each with its own
physics (`phys`, CONTRACT.md Section 7) and current speed `v`.

**Response:** `{"request_id": "R17", "elevator_id": 2, "costs": [..floats..], "algo": "DD", "compute_us": <int>}`
(`elevator_id` is the car index; the PC maps it back to the contract id such as `"E3"`).
`compute_us` is the on-board time spent in `choose_elevator`, measured with `ticks_us()` / `micros()`.

The PC stays the single source of truth for physics. The ESP32 is stateless and pure:
the same input always gives the same output. This is what makes the HIL setup
testable and safe. If the board resets in the middle of a run, nothing is lost, and the
bridge falls back to local DD (marked `FALLBACK` in the outputs). After 3 consecutive
failures a circuit breaker skips the board for the next 25 calls, then probes it again,
so a dead link cannot stall the simulation with repeated timeouts.

## 5. Deployment views

| Mode | `allocation_mode` | Where DD runs | Use |
|---|---|---|---|
| Pure simulation | `LOCAL` | in-process | development, benchmarks |
| HIL via emulator | `ESP32` + host `127.0.0.1` | real firmware code under CPython (`tools/esp32_emulator.py`) | CI, no board needed |
| HIL on hardware | `ESP32` + board IP or BLE name | ESP32 (MicroPython or Arduino) | demo, latency measurements |

## 6. Key design decisions

1. **Time-stepped engine (Δt = 50 ms).** This is simpler than discrete events for a
   live GUI. Within a step, the car state machine consumes the exact remaining time
   across phase boundaries, so phase timings are exact, and only call dispatch is
   quantised to Δt.
2. **Assignment and routing are separate.** The same `CollectivePolicy` is used by DD
   and SCAN, so the benchmark isolates the effect of the *assignment* rule. FCFS uses a
   `SequentialPolicy`, which is what "first-come-first-served" implies.
3. **Stateless allocator over the wire.** The snapshot carries everything the estimator
   needs: position, direction, motion flag, residual busy time, riders, waiting. No
   session state exists on the microcontroller.
4. **Zero runtime dependencies.** Core, simulator, generator and GUI use only the
   standard library. `pytest` is needed for tests, `matplotlib` for charts, and `bleak`
   only for BLE.

## Contract boundary (CONTRACT.md)

In `LOCAL` and `EXTERNAL` allocation modes the simulator and the allocation algorithm exchange only
the course contract's messages: before each `Request` the simulator reports an `ElevatorState`
(`elevator_id`, `time_s`, last floor passed, ordered stop `queue`, `persons`, `load_kg`) for every car,
and the algorithm answers with a `Response` `{request_id, elevator_id}`. The algorithm
([src/algorithm/](../src/algorithm/)) keeps its own model of each car and corrects it from these
reports; it imports nothing from the simulator or the generator, and runs either in-process or as a
separate JSON Lines process (`python -m src.algorithm`). The `ESP32` mode above is the
hardware-in-the-loop path and sends the firmware exact snapshots instead.
