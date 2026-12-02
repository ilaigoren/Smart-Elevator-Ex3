# Testing Strategy

Run everything with:

```bash
python -m pytest -v         # ~30 s, 252 tests (1 skipped without g++)
python -m pytest -k parity  # firmware parity only
ESP32_HOST=192.168.1.50 python -m pytest tests/test_bridge_hil.py   # against a real board
```

## 1. Test pyramid

| Level | File | What is verified |
|---|---|---|
| **Contract: schema + rules** | `test_contract_schema.py` | the schema file equals the one published in CONTRACT.md; the contract's example config is valid and round-trips; extra keys rejected at every level (root, building, metadata, elevator, `boarding_time_s`, `Floors`); bad types and ranges rejected; both `Floors` forms and negative floors; every message definition; **each of the eight Section 13 rules** |
| **Unit: runtime settings** | `test_config.py` | repository config loads; runtime values and keys validated; `EXTERNAL` needs a command; defaults from `metadata` |
| **Unit: routing and cost** | `test_dd_core.py` | `next_stop` / `service_stop` rules; Section 7 travel time (trapezoid, triangle, from cruise speed); exact analytic route timing; per-car physics; busy offset; braking distance of a moving car; marginal cost; tie-break; wire protocol (new and legacy keys) |
| **Unit: physics** | `test_elevator.py` | analytic trip timing; **identical event times for steps 0.01–1 s**; trapezoidal speed profile; short trips never reach `vmax`; per-passenger boarding time; late passenger boards in the same door cycle; capacity; negative floors; express car passes skipped floors; `ElevatorState` is schema-valid with the right queue |
| **Unit: allocators** | `test_allocators.py` | only cars serving `src` and `dst` are candidates (all 3 strategies); no serving car raises; SCAN sweeps within each car's range; DD uses each car's physics |
| **Unit: algorithm** | `test_algorithm_service.py` | **no simulator/generator/GUI imports**; every response on the example config satisfies rule 8; model updated from `ElevatorState`; rule 6 rejections; stall detection; JSONL runner and CLI process |
| **Unit: generator** | `test_generator.py` | every profile yields rule-6-valid, sorted, unique-time requests; express-only pairs never generated; count and rate; metadata hints; seeds; exact `requests.csv` format; malformed files rejected; CLI |
| **Integration** | `test_simulator.py` | 3 rows per request for all algorithms; example config with basement and express car; Section 12 timing to the hundredth; chronological rows; exact-time dispatch; seeded, clamped boarding times independent of the algorithm; capacity; rule 6; online causality; manual `inject`; **DD < SCAN < FCFS** guard |
| **System: three modules** | `test_contract_pipeline.py` | generator, simulator and algorithm run **as separate processes** on `example.config.json`; exact headers and sorting; ASSIGN/PICKUP/DROPOFF consistency; external allocator output byte-identical to in-process; foreign files rejected; a rogue allocator violating rule 8 is caught |
| **Hardware-in-the-loop** | `test_bridge_hil.py` | `/health`; remote decision equals local; firmware run gives a byte-identical `output.csv` (small and example configs); only serving cars are sent; fallback and circuit breaker; firmware HTTP routes; BLE framing |
| **Firmware parity** | `test_firmware_parity.py` | MicroPython `dd_core.py` is byte-identical; portable constructs only (AST check); **C++ `dd_core.h` compiled with `g++ -Wall -Wextra -Werror` matches Python on 300+ scenarios with per-car physics** (skipped without `g++`) |
| **GUI / API** | `test_dashboard.py`, `test_race.py`, `test_sensors.py` | API schema, controls, manual calls, `output.csv` export, example config in the dashboard; lock-step race; sensors, obstruction hold, stall avoidance |

## 2. Edge cases covered

| Edge case | Test |
|---|---|
| Car at full capacity, more passengers waiting | `test_capacity_is_never_exceeded`, `test_full_car_ignores_pickups`, `test_choose_avoids_full_car`, `test_capacity_never_exceeded_under_heavy_up_peak` |
| Simultaneous calls (same timestamp) | `test_simultaneous_calls` |
| Lowest and highest floors, negative floors (basements) | `test_negative_floors`, `test_both_floor_formats_and_negative_floors`, `test_example_config_with_basement_and_express_car` |
| Call at the car's current floor | `test_pickup_at_current_floor_needs_no_travel`, `test_idle_car_serves_its_own_floor_first` |
| Opposite-direction caller on the car's path | `test_up_car_skips_opposite_direction_pickup_on_the_way`, `test_direction_consistency_no_wrong_way_boarding` |
| Call arriving while doors are opening | `test_passenger_assigned_while_doors_open_boards_same_cycle`, `test_snapshot_during_door_opening_reflects_planned_transfer` |
| Express car / floors a car skips | `test_express_car_passes_skipped_floors_without_stopping`, `test_only_cars_serving_src_and_dst_are_candidates`, `test_express_only_pairs_are_never_generated` |
| Equal costs | `test_choose_ties_go_to_lowest_id`, `test_fcfs_picks_shortest_queue_then_lowest_id` |
| Invalid input (src = dst, negative time, unserved floors, bad CSV, extra keys) | `test_invalid_request_object_rejected`, `test_requests_violating_rule6_rejected`, `test_malformed_csv_rejected`, `test_bad_call_rejected`, `test_extra_keys_rejected_everywhere` |
| Network failure, timeout, malformed JSON from or to the board | `test_unreachable_board_*`, `test_firmware_http_routes`, `test_firmware_ble_framing` |

## 3. Hardware-in-the-loop procedure

HIL is staged so that most of it runs in CI without a board:

1. **Emulated HIL (automatic).** `tools/esp32_emulator.py` imports the *actual*
   `esp32/micropython/esp32_allocator.py` firmware module under CPython and serves it over
   TCP. The bridge, JSON protocol, request parsing and DD logic are all exercised.
2. **Board HIL, WiFi (manual or CI with a runner).** Flash the board (see
   `esp32/README.md`), then run `ESP32_HOST=<ip> python -m pytest tests/test_bridge_hil.py`.
   The same tests run against the real device. Then run
   `python -m src.main --mode ESP32 --esp32-host <ip>` and compare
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
