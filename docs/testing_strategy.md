# Testing Strategy

Run everything with:

```bash
python -m pytest            # ~5 s, 109 tests
python -m pytest -k parity  # firmware parity only
ESP32_HOST=192.168.1.50 python -m pytest tests/test_bridge_hil.py   # against a real board
```

## 1. Test pyramid

| Level | File | What is verified |
|---|---|---|
| **Unit: configuration** | `test_config.py` | repository config loads; every invalid value or unknown key raises `ConfigError`; overrides re-validate; JSON round-trip |
| **Unit: routing and cost** | `test_dd_core.py` | `next_stop`: idle at own floor, nearest stop, skipping opposite-direction pickups, turnaround at the farthest pickup, a full car ignores pickups, a moving car never stops in place, reversal. `service_stop`: alight and board, capacity order, keep or reverse direction, idle at the end. `simulate`: exact analytic timing, busy offset, half-accel when moving. Marginal cost: grouping is cheaper, delay to existing riders is counted, avoids a full car, tie-break, wire protocol |
| **Unit: physics** | `test_elevator.py` | analytic trip timing (±Δt), pickup at the current floor, capacity never exceeded, negative and boundary floors, out-of-building rejection, snapshot during door opening, FCFS no ride sharing, collective ride sharing, no wrong-way boarding |
| **Unit: allocators** | `test_allocators.py` | factory and policy pairing; FCFS shortest queue; SCAN sweep distance (7 parametrised cases); SCAN treats a car with no work as idle; DD argmin and `last_costs` |
| **Unit: generator** | `test_generator.py` | every profile yields valid, sorted, in-range requests; Poisson rate; up-peak and down-peak lobby share 80–95 %; lunch mix; seed reproducibility; CSV and JSON round-trip; malformed files rejected |
| **Integration** | `test_simulator.py` | every request picked up and dropped off exactly once, for all 3 algorithms; events at the right floors; heavy up-peak keeps the capacity invariant; 20 simultaneous calls; boundary-floor trips; exact single-journey timing and ETA; determinism; online causality (no dispatch before `t`); manual `inject`; **DD < SCAN < FCFS** regression guard; output CSV schemas, ordering, and completeness |
| **Hardware-in-the-loop** | `test_bridge_hil.py` | `/health`; remote decision and costs equal local; full simulation in `ESP32` mode is identical to `LOCAL`; unreachable board leads to `FALLBACK` (or `BridgeError` without fallback); circuit breaker stops retrying a dead board; ESP32 mode requires DD; firmware HTTP routes (200/400/404); BLE newline framing; HTTP response format |
| **Firmware parity** | `test_firmware_parity.py` | MicroPython `dd_core.py` is byte-identical; `dd_core` uses only portable constructs (AST check); **C++ `dd_core.h` compiled with `g++ -Wall -Wextra -Werror` matches Python on 300+ scenarios** |
| **GUI / API** | `test_dashboard.py` | page served; `/api/state` schema; reset, algorithm switch, manual call, run to completion; invalid call → HTTP 400 |

## 2. Edge cases covered

| Edge case | Test |
|---|---|
| Car at full capacity, more passengers waiting | `test_capacity_is_never_exceeded`, `test_full_car_ignores_pickups`, `test_choose_avoids_full_car`, `test_capacity_never_exceeded_under_heavy_up_peak` |
| Simultaneous calls (same timestamp) | `test_simultaneous_calls` |
| Lowest and highest floors, negative floors (basements) | `test_boundary_floors`, `test_boundary_floor_trips` |
| Call at the car's current floor | `test_pickup_at_current_floor_needs_no_travel`, `test_idle_car_serves_its_own_floor_first` |
| Opposite-direction caller on the car's path | `test_up_car_skips_opposite_direction_pickup_on_the_way`, `test_direction_consistency_no_wrong_way_boarding` |
| Call arriving while doors are opening | `test_snapshot_during_door_opening_reflects_planned_transfer` |
| Equal costs | `test_choose_ties_go_to_lowest_id`, `test_fcfs_picks_shortest_queue_then_lowest_id` |
| Invalid input (src = target, negative time, outside building, bad CSV) | `test_invalid_request_rejected`, `test_requests_outside_building_rejected`, `test_csv_missing_column`, `test_bad_call_rejected` |
| Network failure, timeout, malformed JSON from or to the board | `test_unreachable_board_*`, `test_firmware_http_routes`, `test_firmware_ble_framing` |

## 3. Hardware-in-the-loop procedure

HIL is staged so that most of it runs in CI without a board:

1. **Emulated HIL (automatic).** `tools/esp32_emulator.py` imports the *actual*
   `esp32/micropython/esp32_allocator.py` firmware module under CPython and serves it over
   TCP. The bridge, JSON protocol, request parsing and DD logic are all exercised.
2. **Board HIL, WiFi (manual or CI with a runner).** Flash the board (see
   `esp32/README.md`), then run `ESP32_HOST=<ip> python -m pytest tests/test_bridge_hil.py`.
   The same tests run against the real device. Then run
   `python -m src.main run --mode ESP32 --esp32-host <ip>` and compare
   `data/output_summary.json` with a `LOCAL` run. The KPIs must be identical, and
   `fallbacks` must be 0.
3. **Board HIL, BLE.** `pip install bleak`, set `"transport": "BLE"` in the config, and run
   the same command. Check `alloc_latency_*` and `fallbacks` in the summary.
4. **Fault injection.** Power-cycle the board in the middle of a run. The simulation must
   complete, with affected requests marked `FALLBACK` in `output_requests.csv`.
5. **Latency budget.** Record `alloc_latency_avg_ms`, `alloc_latency_p95_ms` and
   firmware `compute_us` (`GET /health` → `stats`) in `results_and_conclusion.md` §4.

## 4. Quality gates

* All tests green on every commit, including C++ parity when `g++` is available.
* After editing `src/core/dd_core.py`, copy it to `esp32/micropython/` and mirror the
  change in `dd_core.h`. The parity tests fail until all three agree.
* `test_dd_beats_baselines_on_total_time` guards the project's main claim against
  regressions.
