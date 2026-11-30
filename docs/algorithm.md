# Allocation Algorithms

All three algorithms take the same input: the call `(t, src, target)` and a list of car
snapshots. They differ in **which car** they choose (`src/core/allocator.py`) and, for
FCFS, also in **how a car orders its stops** (`src/core/routing.py`).

## 1. Shared routing rule: destination-aware selective collective

Implemented once in `dd_core.next_stop` / `dd_core.service_stop`. The simulator executes
this rule (`CollectivePolicy`) and the DD estimator replays it.

**Choosing the next stop** for a car at position `pos` with direction `d`:

1. **Idle car** (`d = 0`): if someone assigned to it waits at its own floor, open the doors.
   Otherwise take the direction of the nearest stop.
2. **Sweep in `d`**: the nearest of
   * a rider's destination ahead, or
   * a pickup ahead whose passenger also travels in `d` (only if the car is not full).
3. Otherwise, the **farthest pickup ahead travelling against `d`**. That floor is the
   turnaround point, so those passengers are collected on the way back.
4. Otherwise **reverse** and repeat step 2 and 3 in `-d`.

A moving car ignores its current position and never reverses in place.

**Serving a stop** at floor `f`:

* Riders whose destination is `f` alight.
* New direction: the direction of the remaining riders. If the car is empty, it keeps `d`
  when someone here or ahead needs `d`. Otherwise it takes the direction of the first
  waiting passenger here.
* Assigned passengers at `f` travelling in the new direction board in assignment order,
  up to capacity. The others wait for the car's next pass.

## 2. Destination Dispatch: minimum marginal cost

```
function DD_ALLOCATE(call r = (t, s, d), snapshots σ1..σK):
    for each car k:
        base_k  ← SIMULATE(σk)            # Σ predicted completion times, current work
        with_k  ← SIMULATE(σk ⊕ (s, d))   # same, with r inserted as a waiting passenger
        Δk      ← with_k.cost − base_k.cost
    return argmin_k Δk                     # ties → lowest id

function SIMULATE(σ, extra):
    t ← σ.busy; pos ← σ.pos; dir ← σ.dir; moving ← σ.moving
    riders ← σ.riders; waiting ← σ.waiting (+ extra)
    while riders ∪ waiting ≠ ∅:
        (f, dir) ← NEXT_STOP(pos, dir, moving, riders, waiting)
        if f ≠ pos: t += |f − pos| / v + (α/2 if moving else α)
        (alight, board, dir') ← SERVICE_STOP(f, dir, …)
        t_open ← t + τo
        each alighting passenger completes at t_open + τp·|alight|   → add to cost
        t ← t_open + τp·(|alight| + |board|) + τc
        pos ← f; moving ← false; dir ← dir'
    return cost, stops, finish, new_pickup, new_arrival
```

### Why this works

* **The objective is exact.** Δk is the new passenger's journey plus the delay their
  extra stops, transfers and detours add to every passenger already assigned to car k.
  Minimising it is a greedy step on Σ (arrival − call time) (see
  `optimization_problem.md` §7).
* **Grouping comes for free.** If car k already stops at `s` and `d`, the call adds only
  `2·τp` of transfer time and no new stop, so Δk is small and that car wins. Passengers
  going to the same or nearby floors are batched together.
* **Direction and capacity are respected by construction.** The replay applies the same
  boarding rules as the real car. A full car cannot pick the passenger up until it has
  emptied, which shows up as a large Δ.
* **Prediction matches reality.** Because estimator and executor share one routing rule,
  the predicted arrival differs from the real one only by later calls that the online
  controller could not know about. Measured mean absolute ETA error: **4.5–5.9 s** for DD,
  against 10–16 s when the same estimator is applied to SCAN's choices
  (`results_and_conclusion.md`). The estimate is good enough to display "car C,
  ≈ 40 s" on the hall panel.

### Complexity

For K cars with at most n passengers each, one replay is O(n²): at most 2n stops, each
scanning n entries. One allocation is O(K·n²). With 4 cars and n ≤ 20 that is
≈ 0.1 ms in CPython on a PC (`hil_latency.json`). On an ESP32 the C++ port is
fixed-size and allocation-free. The interpreted MicroPython version is markedly slower.
The firmware reports its on-board compute time as `compute_us` in every response, so
measure it on your board rather than relying on an estimate.

## 3. Baseline: SCAN (sweep-based nearest car)

The classic collective-control dispatcher. The cost is the number of floors the car must
sweep, continuing to the building end before reversing, to reach the caller **already
moving in the caller's direction**:

| Car direction | Caller | Sweep distance |
|---|---|---|
| idle | any | \|src − pos\| |
| up | above, going up | src − pos |
| up | going down | (top − pos) + (top − src) |
| up | below, going up | (top − pos) + (top − bottom) + (src − bottom) |
| down | (mirror image) | … |

The car then routes with the same collective rule as DD. SCAN **ignores load, existing
stops, and destinations**, which is exactly the information destination dispatch adds.

## 4. Baseline: FCFS (first come, first served)

* **Assignment:** the car with the fewest outstanding passengers. Ties go to the lowest id.
* **Routing (`SequentialPolicy`):** each car serves its queue strictly in order. It goes
  to the head passenger's origin, picks them up alone, delivers them, then takes the
  next. There is no ride sharing.

FCFS is fair and simple and has the shortest possible rides, but its throughput is one
passenger per round trip per car, so it saturates early. In our building this happens between
6 and 8 calls/min (see the load sweep).

## 5. Implementations and parity

| File | Language | Notes |
|---|---|---|
| `src/core/dd_core.py` | Python 3 / MicroPython | reference implementation, no imports |
| `esp32/micropython/dd_core.py` | MicroPython | byte-identical copy (test-enforced) |
| `esp32/arduino/esp32_allocator/dd_core.h` | C++ (header-only) | 1:1 port, fixed arrays, no heap |

`tests/test_firmware_parity.py` compiles the C++ header with `g++`. It then feeds it
more than 300 scenarios: real snapshots captured from a running simulation plus random
states covering moving cars, full cars and busy cars. It asserts identical decisions and
costs within 1e-9 relative tolerance.
