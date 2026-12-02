// esp32_allocator.ino - Destination Dispatch allocator for ESP32 (Arduino core).
//
// Same wire protocol and same algorithm (dd_core.h, a 1:1 port of
// src/core/dd_core.py) as the MicroPython firmware.
//
//   WiFi : HTTP REST  GET /health   POST /allocate   (port 80)
//   BLE  : Nordic UART Service, newline-terminated JSON frames
//
// Requirements (Arduino IDE / arduino-cli):
//   * Board package  "esp32" by Espressif (2.x or 3.x)
//   * Library        "ArduinoJson" by Benoit Blanchon (v7.x)
//   * With both WiFi and BLE enabled select a large partition scheme,
//     e.g. Tools > Partition Scheme > "Huge APP (3MB No OTA)".
//
// Set ENABLE_WIFI / ENABLE_BLE below to choose the transport(s).

#define ENABLE_WIFI 1
#define ENABLE_BLE 1

#include <Arduino.h>
#include <ArduinoJson.h>
#include "dd_core.h"

// ------------------------------------------------------------- settings
static const char* WIFI_SSID = "YOUR_WIFI_SSID";
static const char* WIFI_PASSWORD = "YOUR_WIFI_PASSWORD";
static const char* AP_SSID = "ESP32-DD-Allocator";   // fallback access point (IP 192.168.4.1)
static const char* AP_PASSWORD = "elevator123";
static const char* BLE_NAME = "ESP32-DD-Allocator";
static const int LED_PIN = 2;

static dd::CarState g_cars[dd::MAX_CARS];
static double g_costs[dd::MAX_CARS];
static uint32_t g_requests = 0, g_errors = 0, g_last_us = 0, g_max_us = 0;

// ------------------------------------------------- protocol (transport-free)
// Parses an allocation request, runs DD and writes the JSON response.
// Returns false on malformed input (response then holds {"error": ...}).
bool allocateJson(const char* body, size_t len, String& response) {
  JsonDocument doc;
  DeserializationError err = deserializeJson(doc, body, len);
  JsonDocument out;
  if (err) {
    out["error"] = err.c_str();
    serializeJson(out, response);
    g_errors++;
    return false;
  }
  JsonObject req = doc["req"];
  JsonArray els = doc["elevators"];
  JsonObject prm = doc["params"];
  if (req.isNull() || els.isNull()) {
    out["error"] = "missing req/elevators";
    serializeJson(out, response);
    g_errors++;
    return false;
  }
  // default physics (CONTRACT.md Section 7); each car's "phys" overrides it
  dd::Params p{prm["vmax"] | 1.0, prm["acc"] | 0.5, prm["door_open"] | 2.0,
               prm["door_close"] | 2.0, prm["board"] | 1.0};
  int n = 0;
  for (JsonObject e : els) {
    if (n >= dd::MAX_CARS) break;
    dd::CarState& c = g_cars[n++];
    c.id = e["id"] | 0;
    c.pos = e["pos"] | 0.0;
    c.dir = e["dir"] | 0;
    c.moving = e["moving"] | false;
    c.v = e["v"] | 0.0;
    JsonObject ph = e["phys"];
    c.p = p;
    if (!ph.isNull())
      c.p = dd::Params{ph["vmax"] | p.vmax, ph["acc"] | p.acc, ph["door_open"] | p.door_open,
                       ph["door_close"] | p.door_close, ph["board"] | p.board};
    c.busy = e["busy"] | 0.0;
    c.cap = e["cap"] | 1;
    c.nRiders = 0;
    for (JsonVariant r : e["riders"].as<JsonArray>())
      if (c.nRiders < dd::MAX_PAX) c.riders[c.nRiders++] = r.as<int>();
    c.nWaiting = 0;
    for (JsonArray w : e["waiting"].as<JsonArray>()) {
      if (c.nWaiting < dd::MAX_PAX) {
        c.wsrc[c.nWaiting] = w[0].as<int>();
        c.wdst[c.nWaiting] = w[1].as<int>();
        c.nWaiting++;
      }
    }
  }
  int src = req["src"] | 0;
  int target = req["dst"].isNull() ? (req["target"] | 0) : (req["dst"] | 0);

  uint32_t t0 = micros();
  int best = dd::choose_elevator(g_cars, n, src, target, g_costs);
  uint32_t dt = micros() - t0;
  g_requests++;
  g_last_us = dt;
  if (dt > g_max_us) g_max_us = dt;

  out["request_id"] = req["id"] | -1;
  out["elevator_id"] = best;
  JsonArray costs = out["costs"].to<JsonArray>();
  for (int i = 0; i < n; ++i) costs.add(g_costs[i]);
  out["algo"] = "DD";
  out["compute_us"] = dt;
  serializeJson(out, response);
  return true;
}

String healthJson() {
  JsonDocument out;
  out["status"] = "ok";
  out["algo"] = "DD";
  out["version"] = "1.0.0-arduino";
  JsonObject s = out["stats"].to<JsonObject>();
  s["requests"] = g_requests;
  s["errors"] = g_errors;
  s["last_compute_us"] = g_last_us;
  s["max_compute_us"] = g_max_us;
  String r;
  serializeJson(out, r);
  return r;
}

// ------------------------------------------------------------------ WiFi
#if ENABLE_WIFI
#include <WiFi.h>
#include <WebServer.h>
WebServer server(80);

void handleHealth() { server.send(200, "application/json", healthJson()); }

void handleAllocate() {
  digitalWrite(LED_PIN, HIGH);
  String body = server.arg("plain");
  String resp;
  bool ok = allocateJson(body.c_str(), body.length(), resp);
  server.send(ok ? 200 : 400, "application/json", resp);
  digitalWrite(LED_PIN, LOW);
}

void setupWifi() {
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  uint32_t t0 = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - t0 < 15000) delay(250);
  if (WiFi.status() == WL_CONNECTED) {
    WiFi.setSleep(false);  // lower latency
    Serial.printf("WiFi station IP: %s\n", WiFi.localIP().toString().c_str());
  } else {
    WiFi.mode(WIFI_AP);
    WiFi.softAP(AP_SSID, AP_PASSWORD);
    Serial.printf("WiFi AP '%s' IP: %s\n", AP_SSID, WiFi.softAPIP().toString().c_str());
  }
  server.on("/", HTTP_GET, handleHealth);
  server.on("/health", HTTP_GET, handleHealth);
  server.on("/allocate", HTTP_POST, handleAllocate);
  server.onNotFound([]() { server.send(404, "application/json", "{\"error\":\"not found\"}"); });
  server.begin();
  Serial.println("HTTP server on port 80");
}
#endif

// ------------------------------------------------------------------- BLE
#if ENABLE_BLE
#include <BLEDevice.h>
#include <BLEServer.h>
#include <BLEUtils.h>
#include <BLE2902.h>

#define NUS_SERVICE "6E400001-B5A3-F393-E0A9-E50E24DCCA9E"
#define NUS_RX "6E400002-B5A3-F393-E0A9-E50E24DCCA9E"
#define NUS_TX "6E400003-B5A3-F393-E0A9-E50E24DCCA9E"

static BLECharacteristic* g_tx = nullptr;
static volatile bool g_connected = false;
static String g_rxBuf;
static String g_frame;
static volatile bool g_frameReady = false;
static portMUX_TYPE g_mux = portMUX_INITIALIZER_UNLOCKED;

class ServerCb : public BLEServerCallbacks {
  void onConnect(BLEServer*) override { g_connected = true; }
  void onDisconnect(BLEServer* s) override {
    g_connected = false;
    g_rxBuf = "";
    s->getAdvertising()->start();
  }
};

class RxCb : public BLECharacteristicCallbacks {
  void onWrite(BLECharacteristic* c) override {
    // Arduino-ESP32 2.x returns std::string, 3.x returns String - String() accepts both
    String chunk = String(c->getValue().c_str());
    g_rxBuf += chunk;
    int nl = g_rxBuf.indexOf('\n');
    if (nl >= 0) {
      portENTER_CRITICAL(&g_mux);
      g_frame = g_rxBuf.substring(0, nl);
      g_frameReady = true;
      portEXIT_CRITICAL(&g_mux);
      g_rxBuf = g_rxBuf.substring(nl + 1);
    }
    if (g_rxBuf.length() > 8192) g_rxBuf = "";
  }
};

void setupBle() {
  BLEDevice::init(BLE_NAME);
  BLEDevice::setMTU(247);
  BLEServer* srv = BLEDevice::createServer();
  srv->setCallbacks(new ServerCb());
  BLEService* svc = srv->createService(NUS_SERVICE);
  g_tx = svc->createCharacteristic(NUS_TX, BLECharacteristic::PROPERTY_NOTIFY | BLECharacteristic::PROPERTY_READ);
  g_tx->addDescriptor(new BLE2902());
  BLECharacteristic* rx = svc->createCharacteristic(
      NUS_RX, BLECharacteristic::PROPERTY_WRITE | BLECharacteristic::PROPERTY_WRITE_NR);
  rx->setCallbacks(new RxCb());
  svc->start();
  BLEAdvertising* adv = BLEDevice::getAdvertising();
  adv->addServiceUUID(NUS_SERVICE);
  adv->setScanResponse(true);
  BLEDevice::startAdvertising();
  Serial.printf("BLE advertising as '%s'\n", BLE_NAME);
}

void pollBle() {
  if (!g_frameReady) return;
  portENTER_CRITICAL(&g_mux);
  String frame = g_frame;
  g_frameReady = false;
  portEXIT_CRITICAL(&g_mux);

  digitalWrite(LED_PIN, HIGH);
  String resp;
  allocateJson(frame.c_str(), frame.length(), resp);
  resp += "\n";
  size_t chunk = BLEDevice::getMTU() > 23 ? BLEDevice::getMTU() - 3 : 20;
  for (size_t i = 0; i < resp.length() && g_connected; i += chunk) {
    String part = resp.substring(i, i + chunk);
    g_tx->setValue((uint8_t*)part.c_str(), part.length());
    g_tx->notify();
    delay(2);  // let the BLE stack drain its queue
  }
  digitalWrite(LED_PIN, LOW);
}
#endif

// ----------------------------------------------------------- entry points
void setup() {
  Serial.begin(115200);
  pinMode(LED_PIN, OUTPUT);
  digitalWrite(LED_PIN, HIGH);
#if ENABLE_WIFI
  setupWifi();
#endif
#if ENABLE_BLE
  setupBle();
#endif
  digitalWrite(LED_PIN, LOW);
  Serial.println("Destination Dispatch allocator ready");
}

void loop() {
#if ENABLE_WIFI
  server.handleClient();
#endif
#if ENABLE_BLE
  pollBle();
#endif
  delay(1);
}
