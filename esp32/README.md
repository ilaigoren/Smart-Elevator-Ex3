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

`data/sim_config.json`:
```json
"simulation": { "allocation_mode": "ESP32", "algorithm": "DD", ... },
"esp32": { "transport": "HTTP", "host": "192.168.1.50", "port": 80,
           "timeout_sec": 1.5, "fallback_to_local": true }
```
or on the command line:
```bash
curl http://192.168.1.50/health
python -m src.main run --mode ESP32 --esp32-host 192.168.1.50
python -m src.main run --mode ESP32 --transport BLE      # needs: pip install bleak
ESP32_HOST=192.168.1.50 python -m pytest tests/test_bridge_hil.py
```

## Protocol

| Transport | Request | Response |
|---|---|---|
| HTTP | `POST /allocate`, JSON body | JSON body. `GET /health` returns status and stats |
| BLE | write JSON + `\n` to RX `6E400002-…` (chunked to the MTU) | notifications on TX `6E400003-…`, JSON + `\n` |

Payload and response formats are documented in `docs/HLD.md` §4. The board is
stateless: every request carries the full snapshot of all cars.

## No board? Use the emulator

```bash
python tools/esp32_emulator.py --port 8080 --latency-ms 15
python -m src.main run --mode ESP32 --esp32-host 127.0.0.1 --esp32-port 8080
```
The emulator executes `micropython/esp32_allocator.py` itself, so it tests the real
firmware request handling.

## Status LED

GPIO 2 lights during start-up and blinks once per handled allocation.
