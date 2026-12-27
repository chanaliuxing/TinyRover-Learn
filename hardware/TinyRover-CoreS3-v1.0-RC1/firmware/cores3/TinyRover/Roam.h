#pragma once
#include <stdint.h>
#include "RoamMemory.h"

// ROAM only. Pure controller; Gate still owns the link, emergency stops and the
// final veto on actual output. No "open" value: an invalid echo is NOT clear.
struct RoamRange {
  int mm;
  uint32_t at;
  RoamRange(int distance = -1, uint32_t timestamp = 0) : mm(distance), at(timestamp) {}
};

struct Roam {
  enum Phase : uint8_t { Rest, Forward, Back };
  enum Why : uint8_t { none, near, stood, steered, moved, rearNear, floorUsed, lost, halted };
  enum Kind : uint8_t { startup, forwardChoice, reverseChoice };
  enum Evidence : uint8_t { progress = 1, protocol = 2, obstacle = 4, coast = 8, impact = 16 };
  struct Settings {
    // Use the largest measured stopping envelopes across the six actions.
    // Defaults are a conservative diagnostic profile, not field certification.
    uint16_t steerMs = 600, coastMs = 1800, frontMm = 600, rearMm = 550,
             startupMs = 1500, holdMs = 3000;
    uint16_t forwardLimit = 1000, reverseLimit = 1000; // mm/s
    uint16_t forwardHold = 3000, reverseHold = 3000;  // ms of tested continuous power
    bool valid() const {
      return steerMs >= 200 && steerMs <= 1200 && coastMs >= 600 && coastMs <= 5000 &&
             frontMm >= 550 && frontMm <= 3500 && rearMm >= 400 && rearMm <= 1800 &&
             forwardLimit >= 300 && forwardLimit <= 1000 && reverseLimit >= 300 && reverseLimit <= 1000 &&
             forwardHold >= 600 && forwardHold <= 3000 && reverseHold >= 600 && reverseHold <= 3000 &&
             startupMs >= 300 && startupMs <= 1800 && holdMs >= startupMs && holdMs <= 6000;
    }
  };
  struct Leg {
    uint32_t number = 0, start = 0, end = 0;
    uint16_t rolled = 0;
    uint8_t phase = 0, steer = 0, why = 0;
    // Kind 0 is never a training decision. "on" is first commanded output,
    // not physical contact readback. Each drive starts with its own startup.
    uint8_t kind = 0, flags = 0;
    uint32_t on = 0, turn = 0, powered = 0, drive = 0;
  };
  static constexpr unsigned legs = 6;
  static constexpr uint32_t fresh = 220, windowMs = 2000;
  static constexpr int rolledMm = 60;
  Settings settings;
  RoamMemory memory;
  uint32_t dice = 1, initialSeed = 1, last = 0, phaseAt = 0, poweredMs = 0, legNumber = 0, drive = 0;
  Phase phase = Rest;
  bool powered = false, rolling = false;
  int steer = 0, behind = -1, backs = 0, stuck = 0, testAction = 0;
  float v = 0;  // mm/ms. Estimate used to cut power earlier, never to prove movement.
  Leg log[legs] = {};
  const char* over = nullptr;

  void begin(uint32_t now, uint32_t seed, Settings cfg, int action) {
    *this = Roam();
    settings = cfg;
    testAction = action;
    dice = initialSeed = seed ? seed : 1;
    last = phaseAt = now;
  }
  Leg& leg() { return log[legNumber % legs]; }
  void finish(const char* why) {
    if (over) return;
    over = why;
    powered = false;
    steer = 0;
    endLeg(halted);
  }
  void elapsed(uint32_t now) {
    const uint32_t dt = now - last;
    last = now;
    if (powered) {
      poweredMs += dt;
      if (active()) leg().powered += dt;
    }
    v += powered ? .0007f * dt : -.0004f * dt;
    if (v < 0) v = 0;
  }
  void emergency(uint32_t now, const char* reason, bool hit) {
    elapsed(now);
    if (hit && active()) leg().flags |= impact;
    finish(reason);
  }
  // A stale host view may not start a motor or choose another direction.
  // Once suspended, no output, even after a new picture or socket reconnect.
  int step(uint32_t now, RoamRange front, RoamRange rear, bool quiet, bool hostFresh) {
    if (over) return 0;
    if (now - last > 120) {
      emergency(now, "control_stale", false);
      return 0;
    }
    elapsed(now);
    behind = rear.mm;
    if (front.mm < 40 || front.mm > 4000 || rear.mm < 30 || rear.mm > 2000 ||
        now - front.at >= fresh || now - rear.at >= fresh) {
      finish("range_lost");
      return 0;
    }
    if (front.mm <= 350 || (phase == Back && rear.mm <= 300)) {
      if (active() && (phase == Forward || rear.mm <= 300)) {
        leg().flags |= obstacle;
        endLeg(phase == Forward ? near : rearNear);
      }
      finish(front.mm <= 350 ? "front_close" : "rear_close");
      return 0;
    }
    if (suspended) {
      if (hostFresh) finish("link_degraded");
      return 0;
    }
    if (phase == Rest) rest(now, front, rear, quiet, hostFresh);
    else moving(now, front, rear, hostFresh);
    if (!powered || over) return 0;
    return phase == Forward ? (steer ? 4 + steer : 1) : (steer ? 6 + steer : 2);
  }

 private:
  Phase was = Rest;
  bool tracing = false;
  int selected = 0;
  int pendingTurn = 0;
  int lastFront = 0, lastRear = 0;
  bool suspended = false, gliding = false, attempt = false;
  uint32_t atF = 0, atR = 0, atQuiet = 0, lastMoved = 0, sincePower = 0;
  uint32_t movedAt = 0, measuredAt = 0, sinceCoast = 0;
  int refF = 0, refR = 0, nextSteer = 0, reverseSteer = 0, samples = 0;
  int driven = 0, coastF = 0, coastR = 0;
  int minF = 0, minR = 0, maxF = 0, maxR = 0;
  float firstSpeed = 0;

  int roll() {
    dice ^= dice << 13; dice ^= dice >> 17; dice ^= dice << 5;
    return int(dice % 3);
  }
  bool active() { return legNumber && !leg().why; }
  void endLeg(Why why) {
    if (!active()) return;
    leg().end = last;
    leg().why = why;
    if (gliding && !(leg().flags & coast)) leg().flags &= ~protocol;
  }
  void newLeg(Kind kind, int direction) {
    ++legNumber;
    Leg& l = leg();
    l = Leg();
    l.number = legNumber;
    l.start = l.on = last;
    l.drive = drive;
    l.phase = phase;
    l.steer = steer = direction;
    l.kind = kind;
    l.turn = direction ? settings.steerMs : 0;
    l.flags = protocol;
  }
  void suspend() {
    powered = false;
    steer = 0;
    suspended = true;
    endLeg(lost);
  }
  // Rest samples must be separate observations, following the full coast
  // interval. No reversing on a timer, on a still gyro alone or on a new packet
  // carrying the same old range.
  void rest(uint32_t now, RoamRange f, RoamRange r, bool quiet, bool hostFresh) {
    const uint32_t wait = was == Rest ? 600 : settings.coastMs;
    if (now - phaseAt >= wait + 2500) return finish("settle_timeout");
    if (now - phaseAt < wait || !quiet) {
      samples = 0;
      atF = f.at; atR = r.at;
      return;
    }
    if (int32_t(f.at - (phaseAt + wait)) < 0 || int32_t(r.at - (phaseAt + wait)) < 0 ||
        f.at == atF || r.at == atR) return;
    atF = f.at; atR = r.at;
    if (!samples || f.mm - minF > 15 || maxF - f.mm > 15 ||
        r.mm - minR > 15 || maxR - r.mm > 15) {
      samples = 1;
      minF = maxF = f.mm; minR = maxR = r.mm; atQuiet = now;
      return;
    }
    if (f.mm < minF) minF = f.mm;
    if (f.mm > maxF) maxF = f.mm;
    if (r.mm < minR) minR = r.mm;
    if (r.mm > maxR) maxR = r.mm;
    if (++samples < 3 || now - atQuiet < 120) return;
    if (!hostFresh) return suspend();

    // Include observed coast in the escape budget. A short turn against the
    // same obstruction cannot buy another reverse by merely timing out.
    if (was == Forward && attempt && driven >= rolledMm) {
      const int df = coastF - f.mm, dr = r.mm - coastR;
      if (df >= 0 && dr >= 0 && df - dr <= 100 && dr - df <= 100 &&
          driven + (df < dr ? df : dr) >= 300) attempt = false;
    }
    const bool forwardClear = minF >= settings.frontMm + 100;
    const bool rearClear = minR >= settings.rearMm + 100;
    if (!forwardClear && maxF >= settings.frontMm + 100) {
      samples = 0; // straddling the threshold is not a choice to reverse
      return;
    }
    const bool testBack = testAction == 2 || testAction == 7 || testAction == 8;
    const bool back = testAction ? testBack : !forwardClear || was == Forward;
    if (back) {
      if (attempt || was == Back) return finish("repeated_trap");
      if (!rearClear) return finish("no_escape");
      attempt = true;

      reverseSteer = testAction ? (testAction == 2 ? 0 : testAction - 6) : roll();
      if (!testAction) {
        if (was == Forward) {
          const int df = lastFront - f.mm, dr = r.mm - lastRear;
          if (df < -15 || dr < -15 || df - dr > 100 || dr - df > 100)
            memory.clearPath();
          else if (df > 0 && dr > 0)
            memory.push(now, df < dr ? df : dr, 0);
        }
        tracing = memory.retrace(now, 0) >= 0;
        if (tracing) reverseSteer = 0; // consume startup before selecting an arc
        const int prefer = reverseSteer ? 3 - reverseSteer : 1 + (roll() & 1);
        // Once a turn has cleared the last trap, try straight if not rejected.
        nextSteer = memory.evade(prefer, now);
        if (nextSteer < 0) return finish("repeated_trap");
      }
    } else if (!forwardClear) return finish("no_room");

    if (!back) {
      memory.clearPath(); // no pose fix across a detour
      selected = 0;
    }
    if (back) ++backs;
    phase = back ? Back : Forward;
    ++drive;
    v = 0;
    poweredMs = 0;
    driven = 0;
    phaseAt = lastMoved = measuredAt = sincePower = now;
    refF = f.mm; refR = r.mm;
    gliding = rolling = false;
    powered = true;
    newLeg(startup, 0);
  }
  int clearance() const {
    const int base = phase == Back ? settings.rearMm : settings.frontMm;
    // Preserve V22's 980 ms speed margin; add a full hard stop + hysteresis.
    const int dynamic = (phase == Back ? 350 : 400) + int(v * 980);
    return base > dynamic ? base : dynamic;
  }
  void brake(Why why) {
    if (active() && (why == near || why == rearNear)) leg().flags |= obstacle;
    endLeg(why);
    powered = rolling = gliding = false;
    steer = 0;
    if (testAction) return finish(why == moved ? "test_complete" : "test_interrupted");
    if (phase == Forward && why == near) {
      // A normal approach to a new obstacle after sustained progress
      // is not an unsuccessful escape. Keep short failed attempts local.
      if (driven >= 300) memory.failed = 0;
      memory.blocked(selected, last);
      lastFront = refF;
      lastRear = refR;
    }
    coastF = refF;
    coastR = refR;
    was = phase;
    phase = Rest;
    phaseAt = last;
    samples = 0;
  }
  // Require opposing ToF changes, with agreement. This is a conservative
  // progress indication, not odometry; evidence must be renewed for each leg.
  void observe(uint32_t now, RoamRange f, RoamRange r) {
    if (f.at == atF || r.at == atR) return;
    atF = f.at; atR = r.at;
    const int sign = phase == Forward ? 1 : -1;
    const int df = (refF - f.mm) * sign, dr = (r.mm - refR) * sign;
    if (rolling && (df < -200 || dr < -200)) {
      // A new surface can change a beam while turning. Reset the reference
      // without ever crediting that jump as movement or extending a timeout.
      memory.clearPath();
      if (tracing && phase == Back) pendingTurn = 0;
      refF = f.mm; refR = r.mm; measuredAt = now;
      return;
    }
    if (df < rolledMm || dr < rolledMm || df - dr > 100 || dr - df > 100) return;
    const uint32_t dt = now - measuredAt;
    const int mm = (df + dr) / 2;
    if (!dt || mm > int(2 * dt) + 40) return;
    // On a straight measured coast the larger closing rate bounds the
    // end speed under deceleration. Allow for 20 mm range uncertainty.
    const float measured = float(mm) / dt;
    if (!rolling) firstSpeed = measured;
    if ((dt >= 66 || !rolling) && measured > v) v = measured;
    if (!powered && dt >= 130 && measuredAt - sinceCoast < 1000 && df - dr <= 30 && dr - df <= 30) {
      const float upper = float((df > dr ? df : dr) + 20) / dt;
      if (upper < v) v = upper;
    }
    refF = f.mm; refR = r.mm;
    lastMoved = measuredAt = now;
    driven += mm;
    if (!testAction && phase == Forward) {
      memory.push(now, mm, steer);
    } else if (tracing) {
      const int previous = memory.retrace(now, mm);
      pendingTurn = previous < 0 ? 0 : previous;
      // After the straight reverse startup, leave an all-straight trail
      // with a three-point turn. Preserve any recorded bend instead.
      if (previous == 0 && nextSteer && !memory.curved())
        pendingTurn = 3 - nextSteer;
    }
    if (active()) {
      leg().flags |= progress;
      if (gliding && now - sinceCoast >= 60 && (coastF - f.mm) * sign >= rolledMm &&
          (r.mm - coastR) * sign >= rolledMm) leg().flags |= coast;
    }
    if (phase == Forward && driven >= 300) attempt = false;
  }
  void choose(uint32_t now, RoamRange f, RoamRange r) {
    const bool initial = !rolling;
    if (initial) {
      // As in V22, movement was first confirmed at 60 mm after a
      // measured stationary startup. Never apply this bound while moving.
      // Preserve a faster actual approach even if its echo arrived late.
      const float bound = firstSpeed > .38f ? firstSpeed : .38f;
      if (v > bound) v = bound;
      rolling = true;
      movedAt = now;
      leg().rolled = uint16_t(now - phaseAt);
      endLeg(moved);
    }
    int direction = 0;
    if (phase == Back) direction = tracing ? pendingTurn : reverseSteer;
    else if (testAction) direction = testAction == 1 ? 0 : testAction - 4;
    else {
      if (initial && was == Back) direction = nextSteer;
      else if (initial && f.mm < settings.frontMm + 1000)
        direction = 1 + (roll() & 1); // short approach, explore a bend
      else direction = 0;
      selected = direction;
    }
    newLeg(phase == Forward ? forwardChoice : reverseChoice, direction);
    refF = f.mm; refR = r.mm;
    measuredAt = now;
  }
  void moving(uint32_t now, RoamRange f, RoamRange r, bool hostFresh) {
    observe(now, f, r);
    const bool back = phase == Back;
    if ((back ? r.mm : f.mm) <= clearance()) {
      if (!rolling) return finish(back ? "no_escape" : "no_start");
      return brake(back ? rearNear : near);
    }
    if (powered && now - sincePower >= settings.holdMs) return finish("hold_limit");
    if ((!rolling && now - phaseAt >= settings.startupMs) ||
        (rolling && now - lastMoved >= 900)) {
      ++stuck;
      endLeg(stood);
      return finish(rolling ? "stuck" : "no_start");
    }
    if (rolling) {
      if (testAction && now - movedAt >= settings.steerMs) return brake(moved);
      if (back && !testAction && (now - movedAt >= 900 ||
          (driven >= 200 && f.mm >= settings.frontMm + 200))) return brake(moved);
      if (steer && now - (back ? movedAt : leg().start) >= settings.steerMs) steer = 0;
      if (!back && active() && now - leg().start >= windowMs) endLeg(steered);
    }
    // Speed coasting cannot be hidden as a completed turn. An interrupted
    // steering choice stays in the log, but is ineligible for training.
    const float limit = testAction ? 1.f : (back ? settings.reverseLimit : settings.forwardLimit) / 1000.f;
    const uint32_t maxOn = back ? settings.reverseHold : settings.forwardHold;
    const bool timedCoast = !testAction && now - sincePower >= maxOn;
    if (powered && (v >= limit || timedCoast)) {
      if (testAction) return finish("test_interrupted");
      if (steer && active()) leg().flags &= ~protocol;
      steer = 0;
      powered = false;
      gliding = true;
      sinceCoast = now;
      coastF = f.mm; coastR = r.mm;
      if (active()) leg().flags &= ~coast;
    }
    if (!powered) {
      if (!rolling) { ++stuck; endLeg(stood); return finish("no_start"); }
      if (back) {
        if (timedCoast) return brake(moved);
        return finish("speed_limit");
      }
      // A duration-limited glide must not turn into a single-tick pulse.
      if (now - sinceCoast < 200 || v > .6f * limit) return;
      if (!hostFresh) return suspend();
      if (active() && !(leg().flags & coast)) leg().flags &= ~protocol;
      gliding = false;
      powered = true;
      sincePower = now;
    }
    if (rolling && back && tracing && pendingTurn != steer && now - movedAt < settings.steerMs) {
      if (!hostFresh) return suspend();
      endLeg(steered);
      newLeg(reverseChoice, pendingTurn);
      leg().turn = steer ? settings.steerMs - (now - movedAt) : 0;
    }
    if ((!rolling && driven >= rolledMm) || (rolling && !active())) {
      if (!hostFresh) return suspend();
      choose(now, f, r);
    }
  }
};
