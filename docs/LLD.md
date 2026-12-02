# Low-Level Design (LLD)

## 1. Class diagram

```mermaid
classDiagram
    direction LR

    class SimulationConfig {
        <<contract root>>
        +int seed
        +BuildingConfig building
        +from_dict(dict)$ SimulationConfig
        +load(path)$ SimulationConfig
        +serving(src, dst) list
        +check_request(Request)
        +check_response(Request, Response)
        +check_state(ElevatorState)
    }
    class SimConfig {
        +SimulationConfig contract
        +SimulationSpec simulation
        +TrafficSpec traffic
        +Esp32Spec esp32
        +OutputSpec output
        +load(path) SimConfig$
        +from_dict(dict) SimConfig$
        +with_overrides(**sections) SimConfig
        +validate() None
    }
    class ElevatorConfig {
        <<contract Elevator>>
        +str id
        +FloorSet floors
        +int initial_floor
        +float max_weight_kg
        +int max_persons
        +float door_open_s
        +float door_close_s
        +float max_speed_floors_per_s
        +float acceleration_floors_per_s2
        +BoardingTime boarding_time_s
        +serves(*floors) bool
        +physics() dict
    }

    class CallRequest {
        <<frozen dataclass>>
        +str request_id
        +float time_s
        +int src
        +int dst
        +direction Direction
        +to_contract() dict
        +to_wire() dict
    }
    class Passenger {
        +CallRequest request
        +int elevator_id
        +float pickup_time
        +float dropoff_time
        +float predicted_arrival
        +wait_time float
        +total_time float
    }
    class StopEvent {
        <<frozen dataclass>>
        +float timestamp
        +int elevator_id
        +int floor
        +StopAction action
        +int request_id
        +float wait_time
        +float total_time
    }

    class Building {
        +BuildingSpec spec
        +list~Elevator~ elevators
        +snapshots() list~dict~
        +step(now, dt, sink) None
        +is_quiescent() bool
        +contains(floor) bool
    }
    class Elevator {
        +int elevator_id
        +float position
        +int direction
        +ElevatorPhase phase
        +float timer
        +list~Passenger~ riders
        +list~Passenger~ waiting
        +RoutingPolicy policy
        +assign(Passenger) None
        +step(now, dt, sink) None
        +snapshot() dict
        +view() dict
        +route_lists() tuple
        -_decide() bool
        -_move(remaining) float
        -_arrive() bool
        -_transfer(t_open, sink) None
    }
    class RoutingPolicy {
        <<abstract>>
        +next_stop(car, moving) (floor, dir)
        +plan_service(car, floor) (alight, board, new_dir)
    }
    class CollectivePolicy
    class SequentialPolicy
    RoutingPolicy <|-- CollectivePolicy
    RoutingPolicy <|-- SequentialPolicy

    class Allocator {
        <<abstract>>
        +str name
        +type routing_policy
        +SimulationConfig config
        +list~float~ last_costs
        +costs(CallRequest, states) list~float~*
        +select(CallRequest, states) int
    }
    class DestinationDispatchAllocator {
        +costs(r, states) list~float~
        +predict(r, state) dict
    }
    class ScanAllocator {
        +sweep_distance(pos, d, src, pdir) float
    }
    class FCFSAllocator
    Allocator <|-- DestinationDispatchAllocator
    Allocator <|-- ScanAllocator
    Allocator <|-- FCFSAllocator

    class dd_core {
        <<module · MicroPython/C++ portable>>
        +next_stop(pos, d, moving, riders, waiting, load, cap)
        +service_stop(f, d, riders, waiting, load, cap)
        +travel_time(dist, v0, vmax, acc) float
        +simulate(car, params, extra, trace) dict
        +marginal_cost(car, src, dst, params)
        +choose_elevator(states, src, dst, params)
        +handle_allocate(payload) dict
    }

    class HardwareBridge {
        <<abstract>>
        +allocate(CallRequest, states) AllocationResult*
        +close() None
    }
    class LocalBridge
    class Esp32HttpBridge {
        +str host
        +int port
        +health() dict
    }
    class Esp32BleBridge {
        +str device_name
    }
    HardwareBridge <|-- LocalBridge
    HardwareBridge <|-- Esp32HttpBridge
    HardwareBridge <|-- Esp32BleBridge
    class AllocationResult {
        +int elevator_id
        +float latency_ms
        +str source
        +list~float~ costs
    }

    class Simulator {
        +SimConfig cfg
        +Building building
        +Allocator allocator
        +HardwareBridge bridge
        +MetricsLogger metrics
        +float now
        +step() None
        +run() SimulationResult
        +inject(src, target) CallRequest
        +finished() bool
        +view() dict
    }
    class MetricsLogger {
        +dict passengers
        +list~StopEvent~ stop_events
        +dict allocations
        +summary(elevators, algorithm, mode) dict
        +write_stop_log(path) Path
        +write_assignments(path) Path
        +write_summary(summary, path)$ Path
    }
    class RequestGenerator {
        +str profile
        +float rate_per_min
        +generate() list~CallRequest~
    }

    SimConfig *-- SimulationConfig
    SimulationConfig *-- ElevatorConfig
    Simulator o-- SimConfig
    Simulator *-- Building
    Simulator *-- MetricsLogger
    Simulator --> HardwareBridge
    Simulator --> Allocator
    Building *-- Elevator
    Elevator --> RoutingPolicy
    Elevator o-- Passenger
    Passenger --> CallRequest
    LocalBridge --> Allocator
    Esp32HttpBridge --> Allocator : fallback
    DestinationDispatchAllocator ..> dd_core
    CollectivePolicy ..> dd_core
    HardwareBridge ..> AllocationResult
    MetricsLogger o-- StopEvent
    RequestGenerator ..> CallRequest
```

## 2. Elevator state machine

```mermaid
stateDiagram-v2
    [*] --> IDLE
    IDLE --> IDLE : no work
    IDLE --> DOORS_OPENING : stop at current floor (plan non-empty)
    IDLE --> STARTING : next_stop ≠ position  [α/2]
    STARTING --> MOVING
    MOVING --> MOVING : retarget to a nearer/farther floor ahead
    MOVING --> STOPPING : reached target  [α/2]
    STOPPING --> DOORS_OPENING : plan_service ≠ ∅  [τo]
    STOPPING --> IDLE : nothing to serve (plan empty)
    DOORS_OPENING --> DOORS_OPEN : transfer passengers, emit events  [τp·(na+nb)]
    DOORS_OPEN --> DOORS_CLOSING : [τc]
    DOORS_CLOSING --> IDLE
```

Implementation notes (`src/core/elevator.py`):

* `step(now, dt)` loops until `dt` is consumed, so one call can cross several phase
  boundaries. Event timestamps are therefore exact, not quantised to `dt`.
* Who alights and boards is **planned on arrival** (`_arrive`) and **executed when the
  doors are open** (`_transfer`). While the doors are opening, `snapshot()` reports the
  post-transfer lists, so the estimator never double-counts.
* `_move` re-queries `next_stop(moving=True)` every step. A newly assigned stop that is
  still *ahead* of the car becomes the new target, so the car "picks up on the way".
* Capacity is an invariant: `_transfer` raises if it is ever exceeded. Tests assert that
  it never is.

## 3. Public interfaces and types

### `src/core/config.py`
| Method | Signature | Notes |
|---|---|---|
| `SimConfig.load` | `(path: str \| Path) -> SimConfig` | raises `ConfigError` |
| `SimConfig.with_overrides` | `(**sections: Mapping[str, Any]) -> SimConfig` | re-validates |
| `ElevatorConfig.physics` | `() -> dict[str, float]` | `vmax, acc, door_open, door_close, board` (per car) |

### `src/core/models.py`
| Type | Fields |
|---|---|
| `CallRequest(request_id: int, time: float, src: int, target: int)` | validates `src != target`, `time >= 0` |
| `Passenger(request, elevator_id=-1, assign_time, pickup_time, dropoff_time, predicted_arrival)` | derived `wait_time`, `ride_time`, `total_time` |
| `StopEvent(timestamp, elevator_id, floor, action: StopAction, request_id, wait_time, total_time)` | one row of `output_log.csv` |
| `AllocationResult(elevator_id: int, latency_ms: float, source: str, costs: list[float])` | `source ∈ {LOCAL, ESP32-HTTP, ESP32-BLE, FALLBACK}` |

### `src/core/allocator.py`
| Class | `costs(request, states)` returns |
|---|---|
| `DestinationDispatchAllocator` | marginal increase of Σ predicted journey times (s) |
| `ScanAllocator` | sweep distance in floors to reach the caller moving in the caller's direction |
| `FCFSAllocator` | number of outstanding passengers of the car |

`Allocator.select(request, states) -> int` returns the id with the minimum cost. Ties go
to the lowest id.

### `src/core/esp32_bridge.py`
| Class | Constructor |
|---|---|
| `LocalBridge` | `(allocator: Allocator)` |
| `Esp32HttpBridge` | `(host: str, port: int, config: SimulationConfig, fallback: Allocator \| None, timeout_sec: float)` |
| `Esp32BleBridge` | `(device_name: str, config: SimulationConfig, fallback, timeout_sec, address=None)` |
| `AllocatorService` | `(config: SimulationConfig \| dict, algorithm: str)`; `on_state(ElevatorState)`, `on_request(Request) -> Response`, `handle(msg)` |
| `ContractBridge` | `(client: InProcessClient \| SubprocessClient, config)`; sends `ElevatorState`s then the `Request`, validates the `Response` (rule 8) |
| `make_bridge` | `(cfg: SimConfig, allocator: Allocator) -> HardwareBridge` |

### `src/simulator/engine.py`
| Method | Notes |
|---|---|
| `Simulator(cfg, requests=(), bridge=None, allocator=None)` | builds the allocator, bridge and building from `cfg` when they are not injected |
| `step()` | dispatch due calls (time ≤ now), then advance every car by `dt` |
| `run() -> SimulationResult` | until `duration_sec` elapsed and (if `drain`) every passenger is delivered |
| `inject(src, target) -> CallRequest` | manual call at the current time (GUI) |

## 4. Design patterns used

| Pattern | Where | Why |
|---|---|---|
| Strategy | `Allocator`, `RoutingPolicy`, `HardwareBridge` | interchangeable algorithms and transports |
| Factory | `make_allocator`, `make_bridge`, `Building(policy_factory)` | configuration-driven wiring |
| State machine | `Elevator.phase` | explicit, testable car behaviour |
| Observer / sink | `step(..., sink=MetricsLogger.on_stop_event)` | physics does not depend on logging |
| Value objects | frozen dataclasses (`CallRequest`, `StopEvent`, specs) | immutability, safe sharing |
| Adapter / Proxy | `Esp32HttpBridge`, `Esp32BleBridge` | remote allocator behind a local interface |
| Template method | `_RemoteBridge.allocate` → `_exchange` | shared timeout and fallback logic for HTTP and BLE |

## 5. Output schemas

`data/output_log.csv`, one row per stop event, chronological:

| column | meaning |
|---|---|
| `timestamp` | seconds since simulation start |
| `elevator_id` | 0-based car index (GUI shows A, B, C…) |
| `floor` | floor of the stop |
| `action` | `PICKUP` or `DROPOFF` |
| `request_id` | row index of the request in the input file |
| `wait_time` | pickup time − call time |
| `total_time` | arrival time − call time (`DROPOFF` rows only) |

`data/output_requests.csv` is the input format enriched per request with `elevator_id`,
`pickup_time`, `dropoff_time`, `wait_time`, `total_time`, `predicted_arrival` (the DD
estimate at assignment time), `alloc_source` and `alloc_latency_ms`.
