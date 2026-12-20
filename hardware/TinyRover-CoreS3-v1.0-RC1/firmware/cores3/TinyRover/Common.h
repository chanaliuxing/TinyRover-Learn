#pragma once
#include <M5Unified.h>
#include <WiFi.h>
#include <WebServer.h>
#include <Preferences.h>
#include <NimBLEDevice.h>
#include <esp_camera.h>
#include <img_converters.h>
#include <esp_websocket_client.h>
#include <mbedtls/md.h>
#include <Wire.h>
#include <VL53L0X.h>
#include <VL53L1X.h>
#include "Gate.h"
constexpr int pins[] = {8, 9, 18, 17};
portMUX_TYPE mux = portMUX_INITIALIZER_UNLOCKED;
struct Guard {
  Guard() { portENTER_CRITICAL(&mux); }
  ~Guard() { portEXIT_CRITICAL(&mux); }
};
Gate gate;
Data dataNow;
struct Config {
  char ssid[33], pass[64], ip[16], key[33];
} home = {};
char device[20], pass[16], blePin[8];
bool setupMode = false, cam = false;
uint64_t us() { return esp_timer_get_time(); }
uint32_t msNow() { return uint32_t(us() / 1000); }
void outputs() {
  static int prev = -1;
  int mask = bits[gate.moving];
  if (mask == prev) return;
  for (int p : pins) digitalWrite(p, LOW);
  for (int j = 0; j < 4; ++j)
    if (mask & (1 << j)) digitalWrite(pins[j], HIGH);
  prev = mask;
}
void haltLink(const char* cause) {
  Guard l;
  gate.linkFault(msNow(), cause);
  outputs();
}
void safety(void*) {
  for (;;) {
    {
      Guard l;
      gate.tick(msNow(), dataNow);
      outputs();
    }
    vTaskDelay(3);
  }
}
