#pragma once
#include "Common.h"
#include "HostPolicy.h"
#include "OtaPolicy.h"

namespace hostSwitch {
Record record;                          // only the task below and setup() change it
std::atomic<bool> trial(false);
std::atomic<uint32_t> wanted(0);        // an accepted move, for the task to carry out
trUpdate::Health health;                // use only with mux held
char address[16] = "";                  // fixed from setup() until the next start

bool save(const Record& r) {
  Preferences pref;
  if (!pref.begin("trhost", false)) return false;
  const bool saved = pref.putBytes("hosts", &r, sizeof r) == sizeof r;
  pref.end();
  return saved;
}
uint32_t parse(const char* text) {
  IPAddress a;
  return a.fromString(text) ? uint32_t(a[0]) << 24 | uint32_t(a[1]) << 16 | uint32_t(a[2]) << 8 | a[3] : 0;
}
// Mux held. Only a rover that stands, is driven by nobody and is not being updated moves house.
const char* ask(uint32_t key, uint32_t ip, uint32_t seen, uint32_t now) {
  if (otaLocked.load() || trial.load() || setupMode) return "locked";
  if (gate.mode != WEB_BENCH || key != gate.arm) return "locked";
  if (gate.moving || gate.cool) return "busy";
  if (now - seen >= Gate::stepFresh) return "stale";
  if (!local(ip) || ip == record.active) return "invalid";
  gate.stop(now, "host");
  otaLocked.store(true);
  wanted.store(ip);
  return "accepted";
}
void watch(void*) {
  const uint32_t started = msNow();
  uint32_t heard = started;
  for (;;) {
    delay(100);
    const uint32_t now = msNow();
    if (trial.load()) {
      bool good;
      {
        Guard l;
        good = health.ready(now, current.load(), current.load() && gate.linked && now - gate.hb < 300 && !gate.moving);
      }
      const auto state = trUpdate::decide(now - started, good);
      if (state == trUpdate::WAIT) continue;
      if (state == trUpdate::ACCEPT) {
        Record next = record;
        proved(next);
        if (save(next)) {
          record = next;
          heard = msNow();
          trial.store(false);
          otaLocked.store(false);
          continue;
        }
      }
      ESP.restart();                    // the flash still says Trying: back to the host before
    }
    if (const uint32_t ip = wanted.load()) {
      delay(400);                       // the answer goes out first
      Record next = record;
      if (ask(next, ip) && save(next)) ESP.restart();
      wanted.store(0);
      otaLocked.store(false);
      continue;
    }
    bool alive, free;
    {
      Guard l;
      alive = !WiFi.isConnected() || (current.load() && socketState.heartbeat && now - socketState.heartbeatAt < 5000);
      free = !gate.moving && gate.mode != LOCAL && gate.mode != ROAM && gate.mode != BODY_CALIBRATION &&
             !otaLocked.load() && !setupMode;
      if (alive || !free) heard = now;
    }
    Record next = record;
    if (lost(next, now - heard) && save(next)) ESP.restart();
  }
}
// Before anything uses the network. `first` is the host of a rover that has never moved.
void begin(const char* first) {
  Preferences pref;
  if (pref.begin("trhost", true)) {
    if (pref.getBytes("hosts", &record, sizeof record) != sizeof record) record = {};
    pref.end();
  }
  Boot b = boot(record, parse(first));
  if (b.write && !save(record)) {       // without this note a failed trial would repeat for ever
    record.phase = Settled;
    b.trial = false;
  }
  if (otaLocked.load() && b.trial) {    // a new version proves itself with the host it knows
    record.phase = Settled;
    save(record);
    b.trial = false;
  }
  const uint32_t ip = b.trial ? record.other : record.active;
  if (local(ip)) snprintf(address, sizeof address, "%u.%u.%u.%u", ip >> 24, ip >> 16 & 255, ip >> 8 & 255, ip & 255);
  else snprintf(address, sizeof address, "%s", first);
  if (b.trial) {
    otaLocked.store(true);
    trial.store(true);
  }
  if (xTaskCreatePinnedToCore(watch, "host", 4096, nullptr, 2, nullptr, 1) != pdPASS && b.trial) ESP.restart();
}
}
