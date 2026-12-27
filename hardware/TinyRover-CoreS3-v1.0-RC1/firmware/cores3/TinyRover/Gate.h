#pragma once
#include <stdint.h>
#include <string.h>
#include <cmath>
#include "Roam.h"

static const char* const acts[] = {"STOP", "F", "B", "L", "R", "FL", "FR", "BL", "BR"};
static const uint8_t bits[] = {0, 1, 2, 4, 8, 5, 9, 6, 10};
static int actionOf(const char* p) {
  for (int i = 0; i < 9; i++)
    if (!strcmp(acts[i], p)) return i;
  return -1;
}
struct Distance {
  int mm;
  uint32_t at;
  Distance(int m = -1, uint32_t t = 0) : mm(m), at(t) {}
  bool fresh(uint32_t now, uint32_t limit = 220) const { return mm > 0 && now - at < limit; }
};
struct Data {
  Distance front, rear, sonar;
  float ax = 0, ay = 0, az = 0, gx = 0, gy = 0, gz = 0;
  uint32_t imuAt = 0, stableAt = 0, hitAt = 0, tiltAt = 0, envAt = 0, lightAt = 0;
  int hub = 0;
  // Last raw range status. ROAM requires a valid result from each device.
  int frontStatus = -1, rearStatus = -1;
  int bat = -1, mV = -1, prox = -1, ch0 = -1, ch1 = -1, temp100 = -9999, rh100 = -1;
  bool ok = false, tilt = false, hit = false;
};
enum Mode { LOCK, LOCAL, REMOTE, WEB_BENCH, BODY_CALIBRATION, ROAM };
static const char* const names[] = {"LOCK", "LOCAL", "REMOTE", "WEB_BENCH", "BODY_CAL", "ROAM"};
struct Mark {
  uint32_t seq, at, arm;
};
struct Gate {
  static constexpr uint32_t localTouchTimeout = 120;
  static constexpr uint32_t webHoldTimeout = 200;
  // A step is timed here, so it never outlasts the 300 ms heartbeat limit.
  static constexpr uint32_t stepMax = 300;
  static constexpr uint32_t stepFresh = 300;
  static constexpr uint32_t calibrationHoldTimeout = 120;
  Mode mode = LOCK;
  uint32_t arm = 0, holdAt = 0, webGesture = 0, hb = 0, serial = 0, start = 0, duration = 0,
           ended = 0, number = 0, frame = 0;
  uint32_t calibrationHoldAt = 0, stepNumber = 0;
  // It drives by itself here, on its own ranges, so a lost link may last longer: the owner agreed
  // to 3 s on 2026-12-26, for this mode only. Counted from the newest status the host has seen.
  static constexpr uint32_t roamLease = 3000, roamMost = 120000;
  Roam roam;
  Roam::Settings roamSettings;
  uint32_t roamRun = 0, roamSeen = 0, roamAt = 0, roamBudget = 0;
  const char* roamWhy = "";     // why the last run ended
  bool linked = false, cool = false, stepping = false;
  int moving = 0, last = 0;
  const char* why = "boot";
  Mark recent[6] = {};
  void release(uint32_t now, const char* reason) {
    if (moving) {
      if (mode == LOCAL || mode == WEB_BENCH) duration = now - start;
      ended = now;
      cool = true;
      moving = 0;
    }
    stepping = false;
    why = reason;
  }
  void stop(uint32_t now, const char* reason) {
    if (mode == ROAM) {
      if (!roam.over) roam.emergency(now, reason, !strcmp(reason, "impact"));
      roamWhy = reason;
    }
    release(now, reason);
    mode = LOCK;
    ++arm;
  }
  void linkFault(uint32_t now, const char* reason) {
    if (mode != LOCAL && mode != ROAM) stop(now, reason);
  }
  void reset(uint32_t now) {
    linkFault(now, "disconnect");
    linked = false;
    serial = 0;
    memset(recent, 0, sizeof(recent));
  }
  void beat(uint32_t now) {
    if (linked && now - hb >= 300 && webMode()) stop(now, "link_timeout");
    linked = true;
    hb = now;
    if (mode == LOCK) {
      mode = WEB_BENCH;
      webGesture = 0;
      why = "ready";
    }
  }
  bool webMode() const { return mode == REMOTE || mode == WEB_BENCH || mode == BODY_CALIBRATION; }
  const char* block(int a, uint32_t now, const Data& d) const {
    if (!d.ok || now - d.imuAt >= 120) return "imu_stale";
    if (d.hit) return "impact";
    if (d.tilt) return "tilt";
    if (bits[a] & 1) {
      if (!d.front.fresh(now)) return "front_unknown";
      if (d.front.mm < 350 || (d.sonar.fresh(now, 350) && d.sonar.mm < 350)) return "front_close";
    }
    if (bits[a] & 2) {
      if (!d.rear.fresh(now)) return "rear_unknown";
      if (d.rear.mm < 300) return "rear_close";
    }
    return nullptr;
  }
  void tick(uint32_t now, const Data& d) {
    if (linked && now - hb >= 300) {
      linked = false;
      if (webMode()) stop(now, "link_timeout");
    }
    if (mode == LOCAL && moving && now - holdAt >= localTouchTimeout)
      stop(now, "touch_timeout");
    if (mode == WEB_BENCH && moving && stepping) {
      auto r = block(moving, now, d);
      if (r) stop(now, r);
      else if (now - start >= duration) release(now, "complete");
    } else if (mode == WEB_BENCH && moving && now - holdAt >= webHoldTimeout) {
      release(now, "hold_timeout");
    }
    if (mode == BODY_CALIBRATION) {
      if (now - calibrationHoldAt >= calibrationHoldTimeout) stop(now, "calibration_hold_lost");
      else if (!d.front.fresh(now) || !d.rear.fresh(now)) stop(now, "calibration_range_lost");
    }
    if (mode == REMOTE || mode == BODY_CALIBRATION) {
      auto r = block(moving, now, d);
      if (r) stop(now, r);
      else if (moving && now - start >= duration) release(now, "complete");
    }
    if (mode == ROAM) drive(now, d);
    if (cool && now - ended >= 200) cool = false;
  }
  const char* checkRanges(uint32_t now, const Data& d) const {
    if (d.frontStatus != 0 || d.front.mm < 40 || d.front.mm > 4000 || !d.front.fresh(now) ||
        d.rearStatus != 11 || d.rear.mm < 30 || d.rear.mm > 2000 || !d.rear.fresh(now))
      return "range_lost";
    return nullptr;
  }
  void drive(uint32_t now, const Data& d) {
    if (auto r = block(0, now, d)) return stop(now, r);
    if (auto r = checkRanges(now, d)) return stop(now, r);
    if (now - roamSeen >= roamLease) return stop(now, "link_timeout");
    if (now - roamAt >= roamBudget) return stop(now, "complete");
    RoamRange front{d.front.mm, d.front.at}, rear{d.rear.mm, d.rear.at};
    if (d.sonar.fresh(now, 350) && d.sonar.mm < front.mm) front.mm = d.sonar.mm;
    const float gravity2 = d.ax*d.ax + d.ay*d.ay + d.az*d.az;
    const bool quiet = gravity2 >= .94f*.94f && gravity2 <= 1.06f*1.06f &&
                       std::fabs(d.gx) + std::fabs(d.gy) + std::fabs(d.gz) < 8.f;
    const int a = roam.step(now, front, rear, quiet, now - roamSeen < stepFresh);
    if (roam.over) return stop(now, roam.over);
    // Independent of steering and the planner, veto the actual action. Do
    // this BEFORE the "unchanged" fast path, including already held reverse.
    if (a < 0 || a > 8 || a == 3 || a == 4) return stop(now, "invalid_action");
    if (auto r = block(a, now, d)) return stop(now, r);
    if (a == moving) return;
    if (!a) ended = now;
    else {
      start = now;
      duration = frame = 0;
      last = a;
      ++number;
    }
    moving = a;
  }
  // Starts one run, or keeps the same one going. It never starts again by itself, and `seen`, this
  // device's own clock from the newest status the host has, makes late or repeated words useless.
  const char* roamWeb(uint32_t key, uint32_t gesture, uint32_t ms, uint32_t seen, uint32_t seed,
                      uint32_t now, const Data& d, int testAction = 0) {
    tick(now, d);
    if (mode == ROAM) {
      if (key != arm || gesture != roamRun) return "busy";
      if (now - seen >= roamLease) return "stale";
      if (int32_t(seen - roamSeen) > 0) roamSeen = seen;
      return "holding";
    }
    if (mode != WEB_BENCH || key != arm) return "locked";
    if (!gesture || ms < 5000 || ms > roamMost || testAction < 0 || testAction > 8 ||
        testAction == 3 || testAction == 4 || !roamSettings.valid()) return "invalid";
    if (moving || cool) return "busy";
    if (gesture <= webGesture) return "stale";
    webGesture = gesture;
    if (now - seen >= stepFresh) return "stale";
    if (auto r = block(0, now, d)) return r;
    if (auto r = checkRanges(now, d)) return r;
    if (d.front.mm <= 350 || (d.sonar.fresh(now, 350) && d.sonar.mm <= 350)) return "front_close";
    mode = ROAM;
    why = "roam";
    roamWhy = "";
    roamRun = gesture;
    roamSeen = seen;
    roamAt = now;
    roamBudget = ms;
    roam.begin(now, seed, roamSettings, testAction);
    return "accepted";
  }
  bool beginCalibration(uint32_t now, const Data& d) {
    tick(now, d);
    if (moving || cool || !linked || now - hb >= 300 || block(0, now, d) ||
        !d.front.fresh(now) || !d.rear.fresh(now)) return false;
    stop(now, "calibration_ready");
    mode = BODY_CALIBRATION;
    calibrationHoldAt = now;
    return true;
  }
  bool keepCalibration(uint32_t now, const Data& d) {
    tick(now, d);
    if (mode != BODY_CALIBRATION) return false;
    calibrationHoldAt = now;
    return true;
  }
  bool calibrationPulse(int action, uint16_t ms, uint32_t now, const Data& d) {
    tick(now, d);
    if (mode != BODY_CALIBRATION || moving || cool || (action != 1 && action != 2) ||
        ms < 50 || ms > 180 || block(action, now, d)) return false;
    beginHold(action, now);
    duration = ms;
    why = "calibration_pulse";
    return true;
  }
  bool authorize(Mode m, uint32_t now, const Data& d) {
    tick(now, d);
    stop(now, "locked");
    if ((m == REMOTE || m == WEB_BENCH) && !linked) return false;
    if (m == REMOTE && block(0, now, d)) return false;
    mode = m;
    webGesture = 0;
    why = "armed";
    return true;
  }
  void holdLocal(int action, uint32_t now, const Data& d) {
    tick(now, d);
    if (mode != LOCAL) return;
    if (action < 1 || action > 8 || (moving && moving != action)) {
      if (moving) release(now, "released");
      return;
    }
    if (cool) return;
    holdAt = now;
    if (!moving) beginHold(action, now);
  }
  const char* holdWeb(uint32_t key, uint32_t gesture, int action, uint32_t now, const Data& d) {
    tick(now, d);
    if (mode != WEB_BENCH || key != arm) return "locked";
    if (action < 1 || action > 8 || !gesture) return "invalid";
    if (moving) {
      if (stepping || gesture != webGesture || action != moving) return "busy";
      holdAt = now;
      return "holding";
    }
    if (gesture <= webGesture) return "stale";
    if (cool) return "busy";
    webGesture = gesture;
    holdAt = now;
    beginHold(action, now);
    return "accepted";
  }
  // One press of a fixed length. Unlike a hold it obeys the range limits, and
  // nothing the host sends can lengthen it. `seen` is this device's own clock
  // from the telemetry the host decided on, so a delayed command is refused.
  const char* stepWeb(uint32_t key, uint32_t gesture, int action, uint32_t ms, uint32_t seen,
                      uint32_t now, const Data& d) {
    tick(now, d);
    if (mode != WEB_BENCH || key != arm) return "locked";
    if (action < 1 || action > 8 || !gesture || ms < 50 || ms > stepMax) return "invalid";
    if (moving || cool) return "busy";
    if (gesture <= webGesture) return "stale";
    webGesture = gesture;
    if (now - seen >= stepFresh) return "stale";
    if (auto r = block(action, now, d)) return r;
    beginHold(action, now);
    duration = ms;
    stepping = true;
    stepNumber = number;
    why = "step";
    return "accepted";
  }
  const char* releaseWeb(uint32_t key, uint32_t gesture, uint32_t now) {
    if (mode != WEB_BENCH || key != arm) return "locked";
    if (!gesture || gesture < webGesture) return "stale";
    webGesture = gesture;
    if (moving) release(now, "released");
    return "released";
  }
  void beginHold(int action, uint32_t now) {
    start = now;
    duration = 0;
    frame = 0;
    moving = last = action;
    number++;
    why = "hold";
  }
  void observe(uint32_t seq, uint32_t at, uint32_t key) { recent[seq % 6] = {seq, at, key}; }
  const char* fireRemote(uint32_t key, uint32_t seq, int a, uint32_t ms, uint32_t ttl,
                   uint32_t now, const Data& d) {
    tick(now, d);
    if (a == 0) {
      stop(now, "stop");
      return "stop";
    }
    if (a < 1 || a > 8 || ms < 50 || ms > 180 || ttl < 1 || ttl > 300) return "invalid";
    if (mode != REMOTE || key != arm) return "locked";
    if (moving || cool) return "busy";
    const auto& f = recent[seq % 6];
    if (!seq || seq != f.seq || f.arm != arm || now - f.at >= ttl) return "stale";
    auto r = block(a, now, d);
    if (r) {
      stop(now, r);
      return r;
    }
    memset(recent, 0, sizeof(recent));
    start = now;
    duration = ms;
    frame = seq;
    moving = last = a;
    number++;
    why = "pulse";
    return "accepted";
  }
};
