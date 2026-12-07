# ESP32 Destination-Dispatch Allocator

The board runs the **same** DD algorithm as the PC (`src/core/dd_core.py`) and answers
allocation requests over **WiFi (HTTP REST)** and/or **BLE (Nordic UART Service)**. Two
interchangeable firmware variants are provided:

| Variant | Folder | Algorithm file | Transports |
|---|---|---|---|
| MicroPython | `micropython/` | `dd_core.py` (byte-identical copy) | HTTP + BLE |
| Arduino C++ | `arduino/esp32_allocator/` | `dd_core.h` (1:1 port, test-verified) | HTTP + BLE |

## Option A: MicroPython

1. Flash MicroPython firmware for ESP32 (v1.20 or newer) from micropython.org:
   ```bash
   pip install esptool mpremote
   esptool.py --chip esp32 erase_flash
   esptool.py --chip esp32 write_flash -z 0x1000 ESP32_GENERIC-<version>.bin
   ```
2. Edit `micropython/config.py`: WiFi SSID and password, `ENABLE_HTTP`, `ENABLE_BLE`.
3. Copy the files and reset:
   ```bash
   cd esp32/micropython
   mpremote cp dd_core.py esp32_allocator.py ble_server.py config.py main.py :
   mpremote reset
   mpremote repl          # shows "HTTP: listening on http://<ip>:80"
   ```

## Option B: Arduino C++

1. Arduino IDE → Boards Manager → install **esp32 by Espressif** (2.x or 3.x).
   Library Manager → install **ArduinoJson** (v7).
2. Open `arduino/esp32_allocator/esp32_allocator.ino` and set `WIFI_SSID` and
   `WIFI_PASSWORD`. Choose transports with `ENABLE_WIFI` / `ENABLE_BLE`.
3. With both transports enabled, select **Tools → Partition Scheme → Huge APP (3MB No OTA)**.
4. Upload, then open Serial Monitor at 115200 baud to read the IP address.

With `arduino-cli`:
```bash
arduino-cli core install esp32:esp32
arduino-cli lib install ArduinoJson
arduino-cli compile --fqbn esp32:esp32:esp32:PartitionScheme=huge_app esp32/arduino/esp32_allocator
arduino-cli upload -p /dev/ttyUSB0 --fqbn esp32:esp32:esp32:PartitionScheme=huge_app esp32/arduino/esp32_allocator
```

If the board cannot join the configured network, it starts its own access point
`ESP32-DD-Allocator` (password `elevator123`, IP `192.168.4.1`).

## Connect the simulator

The ESP32 link is a runtime setting, not part of the contract config, so it is set on the command
line (any contract `SimulationConfig` works):
```bash
curl http://192.168.1.50/health
python -m src.main --config data/sim_config.json --mode ESP32 --esp32-host 192.168.1.50
python -m src.main --mode ESP32 --transport BLE      # needs: pip install bleak
ESP32_HOST=192.168.1.50 python -m pytest tests/test_bridge_hil.py
```

## Protocol

| Transport | Request | Response |
|---|---|---|
| HTTP | `POST /allocate`, JSON body | JSON body. `GET /health` returns status and stats |
| BLE | write JSON + `\n` to RX `6E400002-…` (chunked to the MTU) | notifications on TX `6E400003-…`, JSON + `\n` |

```json
{"req": {"id": "R1", "src": 0, "dst": 7},
 "elevators": [{"id": 0, "pos": 0.0, "dir": 0, "moving": false, "v": 0.0, "busy": 0.0, "cap": 13,
                "riders": [], "waiting": [],
                "phys": {"vmax": 0.8, "acc": 0.3, "door_open": 2.0, "door_close": 2.5, "board": 1.2}}]}
```
→ `{"request_id": "R1", "elevator_id": 0, "costs": [...], "algo": "DD", "compute_us": ...}`

`phys` carries each car's CONTRACT.md Section 7 physics (an optional top-level `params` block is
the default for cars without one; the older `target` key is still accepted for `dst`). The board
knows nothing about per-car floor sets, so the PC bridge sends **only the cars that stop at both
`src` and `dst`**, and `elevator_id` is the car's index. The board is stateless: every request
carries the full snapshot of those cars.

## Live view in the dashboard

```bash
python -m src.gui.dashboard --esp32-host 192.168.1.50 --open
```
Open **ESP32 Live** in the header (or go straight to `http://127.0.0.1:8765/#esp32`), then press
**Connect**. The dashboard server forwards every request to the board, so the browser needs no CORS
and the firmware needs no change. The view shows:

- **Link:** online/offline status, firmware version, algorithm, the board's request and error
  counters, and the `/health` round-trip time (polled every second while the view is open).
- **Call tester:** sends one destination call. The elevator states sent with it come from the
  running simulation, from a private busy building, or from idle cars. The PC reference decision is
  computed on the **same payload** the board received, so `MATCH` is a direct parity check.
- **TX / RX inspector:** the exact JSON sent to `POST /allocate` and the raw JSON body the board
  returned, with the HTTP status, round-trip time and byte counts. Each panel has a pretty/summary
  toggle and a Copy JSON button.
- **Broadcast log:** every transaction. Click a row to load it into the inspector. **Run live batch**
  sends N random calls one at a time.

The inspector never changes the live simulation. With no board connected it shows
`DISCONNECTED`/`OFFLINE`, and the rest of the dashboard keeps working.

## No board? Use the emulator

```bash
python tools/esp32_emulator.py --port 8080 --latency-ms 15
python -m src.main --mode ESP32 --esp32-host 127.0.0.1 --esp32-port 8080
```
The emulator executes `micropython/esp32_allocator.py` itself, so it tests the real
firmware request handling.

## Status LED

GPIO 2 lights during start-up and blinks once per handled allocation.
