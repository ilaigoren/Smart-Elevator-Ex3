# ESP32 firmware configuration - edit before flashing.

# --- WiFi -----------------------------------------------------------------
# Station mode: join an existing network (recommended; PC and ESP32 on same LAN)
WIFI_SSID = "YOUR_WIFI_SSID"
WIFI_PASSWORD = "YOUR_WIFI_PASSWORD"
WIFI_CONNECT_TIMEOUT_S = 15

# If station mode fails, start an access point instead.
# Connect the PC to this network and use host 192.168.4.1 in sim_config.json.
AP_SSID = "ESP32-DD-Allocator"
AP_PASSWORD = "elevator123"      # >= 8 characters

HTTP_PORT = 80

# --- Transports -------------------------------------------------------------
ENABLE_HTTP = True
ENABLE_BLE = True
BLE_NAME = "ESP32-DD-Allocator"  # must match esp32.ble_device_name

# --- Misc -------------------------------------------------------------------
STATUS_LED_PIN = 2               # on-board LED on most DevKit boards; None to disable
