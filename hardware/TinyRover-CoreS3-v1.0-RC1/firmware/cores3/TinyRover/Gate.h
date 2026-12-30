#pragma once
#include <stdint.h>
#include <string.h>
#include <cmath>
#include "Roam.h"

#if defined(TINYROVER_GUIDE_TOF1) && (TINYROVER_GUIDE_TOF1 != 1 || TINYROVER_GUIDE != 1)
#error "TOF1 requires an explicit experimental GUIDE build"
#endif

// Development only. No release build defines this capability.
#ifndef TINYROVER_GUIDE
#define TINYROVER_GUIDE 0
#endif
#if TINYROVER_GUIDE == 1
#include "GuideWire.h"
#endif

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
#if TINYROVER_GUIDE_TOF1 == 1
  // One boot, including rest, link resets and hub retries. Never infer a board
  // variant from a missing sensor. An ACK binds this boot to the extra veto.
  bool sonarSeen = false, sonarAbsent = false, sonarFault = false;
  uint32_t sonarProbeAt = 0;
  void probeSonar(int status, uint32_t now) {
    if (status == 0) sonarSeen = true;
    sonarAbsent = !sonarSeen && status == 2;  // explicit address NACK only
    sonarProbeAt = now;
  }
#endif
  float ax = 0, ay = 0, az = 0, gx = 0, gy = 0, gz = 0;
  uint32_t imuAt = 0, stableAt = 0, hitAt = 0, tiltAt = 0, envAt = 0, lightAt = 0;
  int hub = 0;
  // Raw sensor status of the last reading, -1 when there is none. Telemetry only: it
  // tells "nothing in range" from a fault. The two sensors number them differently.
  int frontStatus = -1, rearStatus = -1;
  int bat = -1, mV = -1, prox = -1, ch0 = -1, ch1 = -1, temp100 = -9999, rh100 = -1;
  bool ok = false, tilt = false, hit = false;
  float shake = -1;                     // how much the accelerometer jitters, in g: it rolls, or it does not. -1: not known
  bool lean = false;                    // 30 degrees or more in the last second: it climbs on something
  bool fallen = false;                  // tilted without a break for 0.3 s: lying over, not a knock
};
// Reserved even in builds without the guarded command. No generic authorization.
enum Mode { LOCK, LOCAL, REMOTE, WEB_BENCH, BODY_CALIBRATION, ROAM, GUIDED };
static const char* const names[] = {"LOCK", "LOCAL", "REMOTE", "WEB_BENCH", "BODY_CAL", "ROAM", "GUIDED"};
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
  uint32_t touches = 0;         // fingers that stopped something, so the host can tell them from a lost link
  // It drives by itself here, on its own ranges, so a lost link may last longer: the owner agreed
  // to 3 s on 2026-12-26, for this mode only. Counted from the newest status the host has seen.
  static constexpr uint32_t roamLease = 3000, roamMost = 120000;
  Roam roam;
  uint32_t roamRun = 0, roamSeen = 0, roamAt = 0, roamBudget = 0;
  const char* roamWhy = "";     // why the last run ended
  bool linked = false, cool = false, stepping = false;
  int moving = 0, last = 0;
  const char* why = "boot";
  Mark recent[6] = {};
#if TINYROVER_GUIDE == 1
  // No permission is retained. Require a new image after each attempt, stop or lost stream.
  GuideDone guideDone;
#if TINYROVER_GUIDE_TOF1 == 1
  static constexpr uint32_t guideMin = 150, guideMax = 150;
#else
  static constexpr uint32_t guideMin = 50, guideMax = 180;
#endif
  uint32_t guideFrame = 0, guideStillAt = 0, guideCheckAt = 0, guideTouchAt = 0;
  int guideRange = 0;
  bool guideClear = false, guideStill = false;
  const char* guideBlock(uint32_t now, const Data& d) const {
    if (!linked || now - hb >= 300) return "link_timeout";
    if (!guideClear || now - guideTouchAt >= localTouchTimeout) return "touch";
    if (auto r = block(1, now, d)) return r;
    if (d.lean || d.fallen) return "tilt";
    if (!std::isfinite(d.ax) || !std::isfinite(d.ay) || !std::isfinite(d.az) ||
        !std::isfinite(d.gx) || !std::isfinite(d.gy) || !std::isfinite(d.gz) ||
        !std::isfinite(d.shake) || d.shake < 0) return "imu_stale";
    const float gravity2 = d.ax*d.ax + d.ay*d.ay + d.az*d.az;
    if (!(gravity2 >= .64f && gravity2 <= 1.44f)) return "imu_unstable";
    if (d.frontStatus != 0 || !d.front.fresh(now, 120) || d.front.mm > 4000) return "front_unknown";
#if TINYROVER_GUIDE_TOF1 == 1
    if (!d.front.fresh(now, 100) || d.front.mm > 2000) return "front_unknown";
    if (d.front.mm < 1000) return "front_close";
    if (d.sonarFault) return "sonar_unknown";
    if (d.sonarSeen || d.sonar.mm != -1 || d.sonar.at != 0) {
      if (!d.sonarSeen || !d.sonar.fresh(now, 350) || d.sonar.mm > 4500) return "sonar_unknown";
      if (d.sonar.mm < 1000) return "front_close";
    } else if (!d.sonarAbsent || now - d.sonarProbeAt >= 2500) return "sonar_unknown";
#else
    if (!d.sonar.fresh(now, 350) || d.sonar.mm > 4500) return "sonar_unknown";
    if (d.front.mm < 800 || d.sonar.mm < 800) return "front_close";
#endif
    return nullptr;
  }
  void guideTick(uint32_t now, const Data& d) {
    if (mode == GUIDED) {
      if (auto r = guideBlock(now, d)) stop(now, r);
      else if (moving != 1 || duration < guideMin || duration > guideMax) stop(now, "invalid");
      else if (now - start >= duration) stop(now, "complete");
      return;
    }
    if (mode != WEB_BENCH || moving || cool || guideBlock(now, d) || d.shake >= .04f ||
        std::fabs(d.gx) > 3 || std::fabs(d.gy) > 3 || std::fabs(d.gz) > 3) {
      guideStill = false;
      return;
    }
    if (!guideStill || now - guideCheckAt >= 120 || d.front.mm - guideRange > 8 ||
        guideRange - d.front.mm > 8) {
      guideStill = true;
      guideStillAt = now;
      guideRange = d.front.mm;
    }
    guideCheckAt = now;
  }
  void guideLost(uint32_t now) {
    guideFrame = 0;
    guideStill = false;
    if (mode == GUIDED) stop(now, "video_lost");
  }
  const char* guide(uint32_t key, uint32_t seq, uint32_t ms, uint32_t ttl,
                    uint32_t now, const Data& d) {
    tick(now, d);
    if (mode != WEB_BENCH || key != arm || !linked) return "locked";
    if (moving || cool) return "busy";
    if (!seq || seq != guideFrame) return "stale";
    guideFrame = 0;
    if (ms < guideMin || ms > guideMax || !ttl || ttl > guideMax) return "invalid";
#if TINYROVER_GUIDE_TOF1 == 1
    if (ttl != guideMax) return "invalid";
#endif
    const auto& f = recent[seq % 6];
    if (f.seq != seq || f.arm != arm || now - f.at >= ttl) return "stale";
    if (auto r = guideBlock(now, d)) return r;
    if (!guideStill || now - guideStillAt < 300) return "unsettled";
    guideStill = false;
    mode = GUIDED;
    beginHold(1, now);
    frame = seq;
    duration = ms;
    why = "guide";
    return "accepted";
  }
#endif
  void release(uint32_t now, const char* reason) {
    if (moving) {
#if TINYROVER_GUIDE == 1
      if (mode == GUIDED) {
        guideDone.id = number;
        guideDone.arm = arm;
        guideDone.seq = frame;
        guideDone.end = now;
        guideDone.result = reason;
      }
#endif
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
      roam.last = now;
      if (!roam.over) roam.finish(reason);
      roamWhy = reason;
    }
    release(now, reason);
    mode = LOCK;
#if TINYROVER_GUIDE == 1
    guideFrame = 0;
    guideStill = false;
#endif
    ++arm;
  }
  void linkFault(uint32_t now, const char* reason) {
    if (mode != LOCAL && mode != ROAM) stop(now, reason);
  }
  void reset(uint32_t now) {
    linkFault(now, "disconnect");
    linked = false;
    serial = 0;
#if TINYROVER_GUIDE == 1
    guideDone.result = nullptr;
#endif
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
  bool webMode() const { return mode == REMOTE || mode == WEB_BENCH || mode == BODY_CALIBRATION || mode == GUIDED; }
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
#if TINYROVER_GUIDE == 1
    guideTick(now, d);
#endif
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
  void drive(uint32_t now, const Data& d) {
    if (now - roamSeen >= roamLease) return stop(now, "link_timeout");
    if (now - roamAt >= roamBudget) return stop(now, "complete");
    if (!d.ok || now - d.imuAt >= 120) return stop(now, "imu_stale");
    if (d.fallen) return stop(now, "tilt");
    RoamRange front, rear;
    front.at = d.front.at;
    rear.at = d.rear.at;
    // 2 and 7, and 4, 6 and 9: a working sensor that sees nothing in reach.
    front.mm = d.front.mm > 0 ? d.front.mm
             : d.frontStatus == 2 || d.frontStatus == 7 ? RoamRange::open
             : d.frontStatus == 0 ? 20 : -1;            // a good answer, but too near to give a number
    rear.mm = d.rear.mm > 0 ? d.rear.mm
            : d.rearStatus == 4 || d.rearStatus == 6 || d.rearStatus == 9 ? RoamRange::open
            : d.rearStatus == 11 ? 20 : -1;
    if (d.sonar.fresh(now, 350) && d.sonar.mm < front.mm) front.mm = d.sonar.mm;
    const int a = roam.step(now, front, rear, d.rearStatus < 0, d.hit || d.tilt || d.lean, d.gy, d.shake, d.tilt || d.lean);
    if (roam.over) return stop(now, roam.over);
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
  // `pick`: how many of 100 choices of the way are drawn by lot, see Roam.h.
  const char* roamWeb(uint32_t key, uint32_t gesture, uint32_t ms, uint32_t seen, uint32_t seed,
                      uint32_t now, const Data& d, int pick = 0) {
    tick(now, d);
    if (mode == ROAM) {
      if (key != arm || gesture != roamRun) return "busy";
      if (now - seen >= roamLease) return "stale";
      if (int32_t(seen - roamSeen) > 0) roamSeen = seen;
      return "holding";
    }
    if (mode != WEB_BENCH || key != arm) return "locked";
    if (!gesture || ms < 5000 || ms > roamMost) return "invalid";
    if (moving || cool) return "busy";
    if (gesture <= webGesture) return "stale";
    webGesture = gesture;
    if (now - seen >= stepFresh) return "stale";
    if (auto r = block(0, now, d)) return r;
    mode = ROAM;
    why = "roam";
    roamWhy = "";
    roamRun = gesture;
    roamSeen = seen;
    roamAt = now;
    roamBudget = ms;
    roam.begin(now, seed, 500, pick);
    return "accepted";
  }
  // What the newest picture showed, in tenths of a metre: left * 10000 + middle * 100 + right. It
  // starts nothing and adds no time to a run.
  const char* roamLook(uint32_t key, uint32_t gesture, uint32_t packed, uint32_t taken, uint32_t now) {
    if (mode != ROAM || key != arm || gesture != roamRun) return "locked";
    if (packed > 999999) return "invalid";
    if (now - taken >= Roam::eyeFresh) return "stale";
    roam.look(now, taken, int(packed / 10000) * 100, int(packed / 100 % 100) * 100, int(packed % 100) * 100);
    return "seen";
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
    if (m == GUIDED) return false;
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
  void observe(uint32_t seq, uint32_t at, uint32_t key) {
    recent[seq % 6] = {seq, at, key};
#if TINYROVER_GUIDE == 1
    guideFrame = mode == WEB_BENCH && !moving && !cool && key == arm ? seq : 0;
#endif
  }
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
