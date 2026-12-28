#pragma once
#include <atomic>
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
#include "LinkRecovery.h"
// Forward, back, left, right. 2026-12-26: 18 turned the car right and 17 left.
constexpr int pins[] = {8, 9, 17, 18};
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
char device[20], pass[16];
bool setupMode = false, cam = false;
#ifdef TINYROVER_BODY_CALIBRATION
// Access under Guard, including the output task and WebSocket command handler.
bool calibrationPage = false;
#endif
uint64_t us() { return esp_timer_get_time(); }
uint32_t msNow() { return uint32_t(us() / 1000); }
struct LinkRecord {
  uint32_t number, at, session, event, detail;
};
constexpr unsigned linkHistorySize = 12;
LinkRecord linkHistory[linkHistorySize] = {};
uint32_t linkRecordNumber = 0, diagnosticSession = 0;
std::atomic<uint32_t> current(0);
DisconnectJournal disconnectJournal;
SocketState socketState;
bool journalReady = false, socketEnabled = false;

std::atomic<uint32_t> senderAt(0);   // the network sender's last round
std::atomic<uint32_t> ramBlock(0);   // largest free piece of internal memory
std::atomic<int> voiceState(0);      // 0 none, 1 off, 2 connected, 3 too little memory to start, 4 left for memory, 5 no model
std::atomic<bool> resting(false);    // standby: Wi-Fi stays, no command may start the motors

// Call with mux held. The sender reports the retained history after reconnect.
void recordLinkEvent(LinkEvent event, uint32_t detail = 0) {
  const bool rests = resting.load();
  if (rests && event == appHeartbeatLate) return;   // the console speaks once a second then
  const uint32_t number = ++linkRecordNumber;
  const auto now = us() / 1000;
  linkHistory[(number - 1) % linkHistorySize] = {number, uint32_t(now), diagnosticSession, event,
                                                detail};
  if (journalReady && !rests) disconnectJournal.observe(event, detail, diagnosticSession, now);
}
std::atomic<bool> otaLocked(false);
void outputs() {
  static int prev = -1;
  int mask = otaLocked.load() || resting.load() ? 0 : bits[gate.moving];
#ifdef TINYROVER_BODY_CALIBRATION
  if (calibrationPage != (gate.mode == BODY_CALIBRATION)) mask = 0;
#endif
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
  bool heartbeatLate = false;
  for (;;) {
    {
      Guard l;
      const uint32_t now = msNow();
      const bool late = gate.linked && now - gate.hb >= 300;
      if (late && !heartbeatLate) recordLinkEvent(appHeartbeatLate, now - gate.hb);
      heartbeatLate = late;
      gate.tick(now, dataNow);
      outputs();
    }
    vTaskDelay(3);
  }
}
