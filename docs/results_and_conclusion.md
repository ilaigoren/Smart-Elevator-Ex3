# Results & Conclusion

> Every number below was produced by `python -m src.benchmark` with the repository
> configuration (`data/sim_config.json`) and can be reproduced exactly. Raw data is in
> `docs/results/*.csv` and `hil_latency.json`. Sections marked **TEMPLATE** are for
> your own measurements on a physical ESP32.

## 1. Experimental setup

| Item | Value |
|---|---|
| Building | floors 0–19 (lobby 0), 4 cars |
| Car | capacity 12, 1 floor/s, doors 2 s + 2 s, 1 s per passenger transfer, 2 s accel+decel per trip |
| Traffic | Poisson arrivals, 12 calls/min, 30 min, then drained until every passenger is delivered |
| Profiles | uniform, up-peak (85 % from lobby), down-peak (85 % to lobby), lunch (50 % lobby trips) |
| Repetitions | 3 seeds per (profile, algorithm). Tables show the mean |
| Simulation step | 50 ms |
| Metrics | wait = pickup − call; ride = arrival − pickup; **total = arrival − call** (objective) |

## 2. Benchmark across traffic profiles (12 calls/min)

| Profile | Algorithm | Avg wait (s) | P95 wait (s) | Avg ride (s) | **Avg total (s)** | P95 total (s) | Stops | Floors travelled |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| uniform | **DD** | 25.0 | **58.5** | **18.0** | **43.0** | **82.0** | **611** | 2 793 |
| uniform | SCAN | **23.3** | 63.3 | 24.9 | 48.2 | 101.6 | 632 | **2 110** |
| uniform | FCFS | 344.2 | 654.1 | 13.8 | 358.0 | 668.7 | 710 | 4 846 |
| up-peak | **DD** | 18.0 | **37.5** | **23.0** | **41.0** | **68.0** | **494** | 3 287 |
| up-peak | SCAN | **15.8** | 48.6 | 40.7 | 56.5 | 117.1 | 504 | **1 902** |
| up-peak | FCFS | 575.7 | 1 068.0 | 16.3 | 591.9 | 1 082.5 | 718 | 6 590 |
| down-peak | **DD** | 21.3 | **46.1** | **22.1** | **43.4** | **77.1** | 499 | 3 460 |
| down-peak | SCAN | **20.7** | 55.0 | 32.4 | 53.0 | 109.0 | **496** | **2 491** |
| down-peak | FCFS | 586.9 | 1 070.0 | 16.3 | 603.2 | 1 086.2 | 718 | 6 661 |
| lunch | **DD** | 23.2 | **54.3** | **19.5** | **42.7** | **77.6** | **584** | 2 909 |
| lunch | SCAN | **20.3** | 59.6 | 26.0 | 46.3 | 103.9 | 596 | **2 285** |
| lunch | FCFS | 434.4 | 860.7 | 14.9 | 449.4 | 875.7 | 711 | 5 778 |

FCFS has the shortest *ride* because nobody shares the car. That is not a win: its
average **total** time is 8–14× worse because its queues explode.

![Average total time by profile](results/avg_total_by_profile.png)
![Average waiting time by profile](results/avg_wait_by_profile.png)

### DD relative to the baselines

| Profile | Avg total vs SCAN | Avg total vs FCFS | P95 wait vs SCAN | Avg wait vs SCAN | Floors travelled vs SCAN |
|---|---:|---:|---:|---:|---:|
| uniform | **−10.7 %** | −88.0 % | −7.6 % | +1.7 s | +32 % |
| up-peak | **−27.5 %** | −93.1 % | −22.9 % | +2.2 s | +73 % |
| down-peak | **−18.2 %** | −92.8 % | −16.3 % | +0.6 s | +39 % |
| lunch | **−7.7 %** | −90.5 % | −8.8 % | +3.0 s | +27 % |

## 3. Load sweep (up-peak, 4 → 20 calls/min)

![Load sweep](results/load_sweep_up_peak.png)

| Calls/min | DD total (s) | SCAN total (s) | FCFS total (s) |
|---:|---:|---:|---:|
| 4 | **31.0** | 37.4 | 32.6 |
| 6 | **32.3** | 41.0 | 44.7 |
| 8 | **35.3** | 48.8 | 130.2 |
| 10 | **38.3** | 52.0 | 364.5 |
| 12 | **41.0** | 56.5 | 591.9 |
| 16 | **52.7** | 72.7 | 1 083.5 |
| 20 | **63.5** | 105.8 | 1 549.7 |

* At light load, FCFS beats SCAN: a dedicated car is fast when cars are free.
  It saturates between 6 and 8 calls/min.
* DD is best at every load level. Its advantage over SCAN grows from 6 s to 42 s per
  passenger as traffic rises, because grouping by destination matters more when cars are
  busy.

## 4. Hardware-in-the-loop latency

### 4.1 Measured in this repository (emulated board)

The real MicroPython firmware module ran under CPython behind a real TCP socket on
localhost (`tools/esp32_emulator.py`). Scenario: lunch profile, 10 min, 131 calls.

| Path | Avg (ms) | P50 (ms) | P95 (ms) | Max (ms) | Avg total time (s) | Fallbacks |
|---|---:|---:|---:|---:|---:|---:|
| Local, in-process | 0.089 | 0.087 | 0.140 | 0.214 | 41.80 | 0 |
| HTTP → firmware emulator | 0.809 | 0.778 | 1.124 | 1.360 | **41.80** | 0 |

The KPIs are **identical**: the remote path made the same decision for every call. The
emulator numbers isolate protocol and serialisation overhead and are **not** WiFi or
ESP32 numbers.

### 4.2 TEMPLATE: physical ESP32

Run `python -m src.main run --mode ESP32 --esp32-host <ip>` (and `--transport BLE`), then
copy `alloc_latency_*` from `data/output_summary.json` and `stats.max_compute_us` from
`GET /health`.

| Firmware | Transport | Avg RTT (ms) | P95 RTT (ms) | On-board compute avg/max (µs) | Fallbacks | KPIs identical to LOCAL? |
|---|---|---:|---:|---:|---:|---|
| Arduino C++ | WiFi HTTP | | | | | |
| Arduino C++ | BLE | | | | | |
| MicroPython | WiFi HTTP | | | | | |
| MicroPython | BLE | | | | | |

Analysis checklist: is P95 RTT well below one simulation second? Did any timeout trigger
a fallback? Does `compute_us` grow with queue length, as the O(K·n²) analysis predicts?

## 5. Conclusion and engineering trade-offs

1. **Destination dispatch meets the objective.** DD minimises average total time on every
   profile and load level. It cuts it by 8–28 % against collective SCAN and by about
   90 % against FCFS, and it reduces the p95 total time by 19–42 % against SCAN. The
   largest gain is in up-peak, where grouping lobby passengers by destination cuts the
   ride time by 44 %.
2. **It trades a little waiting for a lot of riding.** DD's average wait is 0.6–3.0 s
   higher than SCAN's, because it sometimes sends a farther car that already stops at
   your floors rather than the nearest one. Its p95 wait is still lower. If the client's
   KPI were *waiting time only*, the cost function should weight wait more heavily than
   ride. The weighted variant is a one-line change in `simulate`.
3. **Energy versus time.** DD travels 27–73 % more floors than SCAN, because more cars
   share the lobby work. A production system would add an energy term
   (λ · Δfloors) to Δk and tune λ.
4. **Predictability is a feature.** Because the estimator replays the executed routing
   rule, DD's arrival-time predictions are within ≈ 5 s on average (`eta_mae`). That is
   good enough for hall-panel ETAs and roughly 2–3.5× more accurate than the same estimator
   applied to SCAN's assignments.
5. **The allocator belongs at the edge.** A stateless JSON protocol plus a pure DD core let
   the same logic run on a PC or a low-cost microcontroller, with byte- or test-verified parity
   and a safe local fallback. The protocol overhead is sub-millisecond, so WiFi or BLE
   latency on real hardware determines whether on-device allocation is viable. Fill in §4.2.
6. **Limitations.** The decision is greedy, online and irrevocable (no re-assignment).
   It has no look-ahead on predicted traffic. The car model has no jerk profile and no
   door re-opening. Arrivals are Poisson with fixed per-profile mixes. Natural extensions:
   re-allocation before the passenger has been told their car, traffic-mode detection,
   parking idle cars at the lobby before up-peak, and an energy-weighted cost.
