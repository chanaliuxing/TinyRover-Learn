#pragma once
#include <stdint.h>

// Driving about by itself, decided here at the pace of the sensors. Pure logic: Gate applies it
// and keeps the impact, tilt, IMU, link and time limits.
// Measured on 2026-12-26 on this car: it needs up to 0.6 s to start, gains about 0.7 m/s in each
// second of holding, rolls on for 0.5 to 0.85 s times its speed, and with the wheels turned from
// standstill it did not move in 15 of 25 presses. So it starts straight and steers once it rolls.
struct RoamRange {
  int mm = -1;          // nearest thing, open for a good answer that none is in reach, -1 for no answer
  uint32_t at = 0;
  static constexpr int open = 9999;
};
struct Roam {
  enum Phase : uint8_t { Rest, Forward, Back };
  enum Why : uint8_t { none, near, stood, steered, moved, rearNear, floorUsed, lost, halted };
  // One stretch with the same phase and steering: what it tried, how long, and what ended it.
  struct Leg {
    uint32_t number = 0, start = 0, end = 0;
    uint16_t rolled = 0;                // ms until the front range showed it moving, 0 for never
    uint8_t phase = 0, steer = 0, why = 0;
  };
  static constexpr unsigned legs = 6;
  static constexpr int keepMm = 100, turnMm = 550, startMm = 800, leastMm = 600, rolledMm = 60;
  static constexpr uint32_t rollMs = 980;           // 850 of rolling and 130 of old readings
  static constexpr uint32_t fresh = 220;
  static constexpr float gain = .0007f, loss = .0004f, fast = 1.f, slow = .6f;     // mm/ms
  uint32_t dice = 1, last = 0, phaseAt = 0, goodAt = 0, movedAt = 0, steerUntil = 0,
           poweredMs = 0, frontAt = 0, rearAt = 0, refAt = 0, validAt = 0, meterAt = 0;
  Phase phase = Rest;
  bool powered = false, rolling = false, started = false;
  int steer = 0, nextSteer = 0, from = -1, ref = -1, nearMm = -1, meterMm = -1, goal = 900,
      behind = 0, backs = 0, stuck = 0;
  float v = 0, path = 0;                // speed and distance, estimated high
  int echo[8] = {};
  Leg log[legs] = {};
  uint32_t legNumber = 0;
  const char* over = nullptr;

  uint32_t roll(uint32_t n) {
    dice ^= dice << 13; dice ^= dice >> 17; dice ^= dice << 5;
    return dice % n;
  }
  void begin(uint32_t now, uint32_t seed, int freeBehind) {
    *this = Roam();
    dice = seed ? seed : 1;
    last = phaseAt = refAt = goodAt = now;
    behind = freeBehind;
  }
  int need() const { return keepMm + int(v * rollMs); }
  Leg& leg() { return log[legNumber % legs]; }

  // Something real behind: two readings very near, or eight in a line. The bare floor also answers
  // near a wall, but those readings jump: 3.5 % of eights lay within 20 mm of a line.
  bool thing() const {
    if (echo[6] > 0 && echo[6] < 150 && echo[7] > 0 && echo[7] < 150) return true;
    float mean = 0, slope = 0;
    for (int i = 0; i < 8; ++i) {
      if (echo[i] <= 0) return false;
      mean += echo[i] / 8.f;
      slope += (i - 3.5f) * echo[i] / 42.f;
    }
    for (int i = 0; i < 8; ++i) {
      const float off = echo[i] - mean - slope * (i - 3.5f);
      if (off > 20 || off < -20) return false;
    }
    return true;
  }
  bool rearClear() const {
    for (int e : echo) if (e != -2) return false;    // -2: a good answer that nothing is there
    return true;
  }
  void finish(const char* why) {
    over = why;
    powered = false;
    endLeg(halted);
  }
  void endLeg(Why why) {
    if (legNumber && !leg().end) {
      leg().end = last;
      leg().why = why;
    }
  }

  // The button to hold now: 0 none, 1 F, 2 B, 5 FL, 6 FR, 7 BL, 8 BR. Sets `over` to end the run.
  int step(uint32_t now, RoamRange front, RoamRange rear, bool rearFault = false) {
    if (over) return 0;
    const uint32_t dt = now - last;
    last = now;
    v += powered ? gain * dt : -loss * dt;
    if (v < 0) v = 0;
    path += v * dt;
    if (powered) poweredMs += dt;
    if (rear.at != rearAt) {
      rearAt = rear.at;
      for (int i = 0; i < 7; ++i) echo[i] = echo[i + 1];
      echo[7] = rear.mm == RoamRange::open ? -2 : rear.mm;
    }
    int f = now - front.at < fresh ? front.mm : -1;
    const bool blind = f < 0 || now - rear.at >= fresh || rearFault;
    if (blind) {
      powered = false;
      if (now - goodAt >= 1500) finish("range_lost");
      return 0;
    }
    goodAt = now;
    if (front.at != frontAt) {
      frontAt = front.at;
      if (f != RoamRange::open) meter(now, f);
    }
    // One missed answer does not clear away what was near a moment ago.
    if (f == RoamRange::open && nearMm > 0 && now - validAt < 400) f = nearMm;
    if (phase == Rest) rest(now, f);
    else if (phase == Forward) forward(now, f);
    else back(now, f);
    if (!powered || over) {
      powered = false;
      return 0;
    }
    const int turn = rolling ? steer : 0;
    return phase == Forward ? (turn ? 4 + turn : 1) : (turn ? 6 + turn : 2);
  }

 private:
  // Real closing speed over 200 ms. It only ever raises the estimate: a full battery is faster.
  void meter(uint32_t now, int f) {
    const int jump = nearMm > 0 ? f - nearMm : 9999;
    if (meterMm < 0 || jump > 250 || jump < -250 || now - meterAt > 600) {
      meterMm = f;
      meterAt = now;
    } else if (now - meterAt >= 200) {
      const float seen = float(phase == Back ? f - meterMm : meterMm - f) / (now - meterAt);
      if (phase != Rest && seen > v) v = seen;
      meterMm = f;
      meterAt = now;
    }
    nearMm = f < 1500 ? f : -1;
    validAt = now;
    if (ref < 0 || f - ref >= 80 || ref - f >= 80) {      // more than a shaky reading
      ref = f;
      refAt = now;
    }
  }
  // It is held but nothing changes ahead. With nothing in reach this takes longer to tell.
  bool stands(uint32_t now) const {
    return now - refAt >= (now - validAt < 500 ? 1500u : 6000u) && now - phaseAt >= 1500;
  }
  void newLeg(uint32_t now) {
    ++legNumber;
    leg() = Leg();
    leg().number = legNumber;
    leg().start = now;
    leg().phase = phase;
    leg().steer = rolling ? steer : 0;
  }
  void enter(Phase next, uint32_t now, int f, Why why) {
    endLeg(why);
    phase = next;
    phaseAt = refAt = now;
    from = ref = f == RoamRange::open ? -1 : f;
    meterMm = -1;
    rolling = powered = false;
    poweredMs = movedAt = 0;
    path = 0;
    if (next != Rest) newLeg(now);
  }
  void nowRolling(uint32_t now, bool seen) {
    if (rolling) return;
    rolling = true;
    // The first 60 mm from rest, seen 130 ms late: it cannot be faster yet, whatever was held.
    if (seen && v > .38f) v = .38f;
    movedAt = now;
    leg().rolled = uint16_t(now - phaseAt);
    if (steer) {                        // the straight start is a leg of its own
      endLeg(moved);
      newLeg(now);
    }
  }
  void rest(uint32_t now, int f) {
    if (now - phaseAt < pause) return;
    v = 0;
    settle(f);
    if (stuck > 4) return finish("stuck");
    const bool canBack = backs < 6 && !(thing() && echo[7] < 400) &&
                         (behind >= 200 || rearClear());
    if (f >= (canBack ? startMm : leastMm) && !(wantBack && canBack)) {
      enter(Forward, now, f, none);
      steer = started ? nextSteer : int(roll(3));
      started = true;
      steerUntil = now + 2500 + roll(2000);
      return;
    }
    if (!canBack) return finish("no_room");
    wantBack = false;
    ++backs;
    goal = 900 + int(roll(600));
    if (f != RoamRange::open && goal < f + 300) goal = f + 300;     // away from what it did not see
    enter(Back, now, f, none);
    steer = 1 + int(roll(2));
  }
  // Floor known to be free behind: what the last leg added or took, measured once it stands.
  void settle(int f) {
    const bool seen = wasFrom > 0 && f != RoamRange::open;
    if (was == Forward && seen && wasFrom > f) behind += wasFrom - f;
    if (was == Back) {
      const int gone = seen ? f - wasFrom : guess;
      behind -= gone > 300 ? gone : 300;            // its nose has turned, so never less than this
    }
    was = Rest;
    behind = behind > 1000 ? 1000 : behind < 0 ? 0 : behind;
  }
  void turnBack(uint32_t now, int f, Why why) {
    was = Forward;
    wasFrom = from;
    enter(Rest, now, f, why);
    pause = 300;                        // then it backs up, which also brakes
    wantBack = true;
  }
  void forward(uint32_t now, int f) {
    const bool seen = f != RoamRange::open;
    if (seen && (from < 0 || f > from)) from = f;
    const int gone = seen && from > 0 ? from - f : 0;
    if (gone >= rolledMm || (!seen && poweredMs >= 900)) nowRolling(now, seen);
    if (gone >= 200) backs = stuck = 0;
    if (f < turnMm) return turnBack(now, f, near);
    if (stands(now)) {
      ++stuck;
      return turnBack(now, f, stood);
    }
    if (rolling && int32_t(now - steerUntil) >= 0) {
      const int next = int(roll(3));
      steerUntil = now + 1500 + roll(2500);
      if (next != steer) {
        steer = next;
        endLeg(steered);
        newLeg(now);
      }
    }
    powered = powered ? v < fast && f >= need() : v <= slow && f >= need() + 50;
  }
  void back(uint32_t now, int f) {
    const bool seen = f != RoamRange::open;
    if (seen && (from < 0 || f < from)) from = f;
    const int gone = seen ? f - from : int(path);
    if (seen ? gone >= rolledMm : poweredMs >= 900) nowRolling(now, seen);
    // Not seen to move: it stands, or the front has nothing to measure against.
    const bool still = !rolling && poweredMs >= 1800;
    const bool used = rolling && !rearClear() && gone + v * 850 >= behind + 200;
    const bool close = thing() && echo[7] < need() + 150;
    if (!still && !used && !close && !(seen && f >= goal) && !(rolling && now - movedAt >= 900)) {
      powered = true;
      return;
    }
    if (still) ++stuck;
    // BR swings the nose to the left, so go on with FL: the other way round.
    nextSteer = rolling ? 3 - steer : 0;
    was = still ? Rest : Back;
    wasFrom = from;
    guess = gone + int(v * 850);
    enter(Rest, now, f, still ? stood : close ? rearNear : used ? floorUsed : moved);
    pause = 600;
  }
  uint32_t pause = 600;
  Phase was = Rest;
  int wasFrom = -1, guess = 0;
  bool wantBack = false;
};
