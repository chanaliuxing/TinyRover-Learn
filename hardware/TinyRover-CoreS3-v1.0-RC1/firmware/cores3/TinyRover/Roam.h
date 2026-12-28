#pragma once
#include <stdint.h>

// Driving about by itself, decided here at the pace of the sensors. Pure logic: Gate applies it
// and keeps the IMU, link and time limits and the stop when it lies over. A knock cuts the motors
// here; it then backs off and goes on, and the fifth one ends the run (agreed with the owner).
// Measured on 2026-12-26 on this car: it needs up to 0.6 s to start, gains about 0.7 m/s in each
// second of holding, rolls on for 0.5 to 0.85 s times its speed, and with the wheels turned from
// standstill it did not move in 15 of 25 presses. So it starts straight and steers once it rolls.
// With a full drive battery it gains about 1.5 m/s in each second and loses only 0.4 to 1 when let
// go; holding the other way stops it from 0.9 m/s in about 0.3 s. The front often sees nothing
// until 0.5 m, so without a reading it goes slowly.
struct RoamRange {
  int mm = -1;          // nearest thing, open for a good answer that none is in reach, -1 for no answer
  uint32_t at = 0;
  static constexpr int open = 9999;
};
struct Roam {
  enum Phase : uint8_t { Rest, Forward, Back };
  enum Why : uint8_t { none, near, stood, steered, moved, rearNear, floorUsed, lost, halted, bumped, seenAhead, doubted, passed };
  // One stretch with the same phase and steering: what it tried, how long, and what ended it.
  struct Leg {
    uint32_t number = 0, start = 0, end = 0;
    uint16_t rolled = 0;                // ms until the front range showed it moving, 0 for never
    uint8_t phase = 0, steer = 0, why = 0;
  };
  static constexpr unsigned legs = 6;
  // Ahead it goes on to about 5 cm, as the owner asked on 2026-12-26; nearer than 4 cm the laser sees nothing.
  // What only the camera sees keeps eyeKeepMm more: the camera measures worse.
  static constexpr int closeMm = 50, eyeKeepMm = 120, keepMm = 100, rolledMm = 60;
  // Without pictures it keeps the old, larger distances.
  struct Room { int turn, start, least, back; };
  bool bold(uint32_t now) const { return looks(now); }
  Room space(uint32_t now) const { return bold(now) ? Room{110, 350, 300, 70} : Room{550, 800, 600, 200}; }
  static constexpr uint32_t rollMs = 980;           // 850 of rolling and 130 of old readings
  static constexpr uint32_t fresh = 220;
  static constexpr float gainMost = .002f, gainLeast = .0006f, loss = .0004f,     // mm/ms
                         fast = .8f, slow = .6f, blindFast = .5f;
  static constexpr uint32_t pushMs = 200;
  static constexpr int bumpsMost = 5, backsMost = 6, peeksMost = 8, tightMost = 40,
                       hopsMost = 3;
  // A small ramp needs a run-up (owner, 2026-12-27: it was too slow for the one to the kitchen). Only where the
  // laser and two pictures see nothing ahead: straight back over the floor it came from, it stands, then one straight push.
  // The estimate counts the time in which the wheels do not turn yet and is then about twice the real speed (a push of
  // 0.8 s gave 0.47 m/s on 2026-12-27). So here it starts from what is possible when the jitter shows it rolling,
  // and goes up to rushFast. If that does not get it over, no more in this run.
  static constexpr int rushOpen = 1200, rushFront = 1000, rushesMost = 2;
  static constexpr uint32_t rushMs = 1300;          // no longer than this if it never rolls
  static constexpr float rushFast = 1.f;
  // The camera sees something and the laser measures clearly further: who is right? It used to turn away every time and
  // never found out (2026-12-28: one of 2927 such pictures was driven past). So a few times in a run it goes on, straight
  // and in small steps, to a little behind the place. The leg before ends as `doubted`, the try as `passed` when nothing was there,
  // as bumped, stood or near when something was. What the camera sees nearer than probeNear it always believes.
  static constexpr int probeNear = 180, probeFar = 1000, probeMore = 300, probeBehind = 150, probesMost = 3, probeHitsMost = 2;
  static constexpr uint32_t probeMs = 10000, probeEvery = 4000;
  // What a picture showed: free floor to the left, straight on and to the right. It can only make
  // the car brake earlier and pick a side; without it the ranges decide alone, as before.
  static constexpr uint32_t eyeFresh = 700;
  // Jitter of the accelerometer, from real drives: rolling 0.19 to 0.31 g, held 0.02 to 0.08, standing under 0.04.
  static constexpr float rollsG = .14f, standsG = .09f;
  static constexpr int open_ = RoamRange::open;
  int eye[3] = {-1, -1, -1};
  uint32_t eyeAt = 0;
  int eyeThen[3] = {-1, -1, -1};        // the picture before it
  uint32_t thenAt = 0;
  bool eyed = false;
  uint32_t dice = 1, last = 0, phaseAt = 0, goodAt = 0, movedAt = 0, steerUntil = 0,
           poweredMs = 0, frontAt = 0, rearAt = 0, refAt = 0, validAt = 0, meterAt = 0;
  Phase phase = Rest;
  bool powered = false, rolling = false, started = false, tight = false,
       offAhead = false;                // it climbed something ahead and has not rolled well off it yet
  int steer = 0, nextSteer = 0, from = -1, ref = -1, nearMm = -1, meterMm = -1, goal = 900,
      behind = 0, backs = 0, stuck = 0, bumps = 0, peeks = 0, out = 0, hops = 0;
  float v = 0, path = 0;                // speed and distance, estimated high
  float turned = 0, turnedThen = 0, hopTurn = 0, legTurn = 0, freeTurn = 0;      // degrees to the left
  float gain = .0015f;                  // a full battery, until the front range shows otherwise
  int echo[8] = {};
  Leg log[legs] = {};
  uint32_t legNumber = 0;
  const char* over = nullptr;
  bool probing = false;                 // on a slow try, see probeNear
  int probes = 0, probeHits = 0;

  uint32_t roll(uint32_t n) {
    dice ^= dice << 13; dice ^= dice >> 17; dice ^= dice << 5;
    return dice % n;
  }
  void begin(uint32_t now, uint32_t seed, int freeBehind) {
    *this = Roam();
    dice = seed ? seed : 1;
    last = phaseAt = refAt = goodAt = rollsAt = standsAt = now;
    behind = freeBehind;
  }
  // In a tight spot, where it used to give up: it turns on the spot in small, slow moves, always
  // the same way round: backwards with the wheels to one side, forwards to the other.
  int turning() const { return rolling || (tight && poweredMs >= 250) ? steer : 0; }
  void corner(uint32_t now) {
    if (tight) return;
    tight = true;
    rush = false;
    backs = peeks = 0;
    turned = turnedThen = hopTurn = legTurn = freeTurn = 0;
    out = !looks(now) || eye[0] == eye[2] ? 1 + int(roll(2)) : eye[0] > eye[2] ? 1 : 2;
  }
  void free() { tight = false; backs = peeks = hops = 0; }
  // Room ahead again after it turned a little: no more small moves.
  bool opens(uint32_t now, int f) const {
    return (turned > 60 || turned < -60) && f >= 600 && looks(now) && eye[1] >= 600;
  }
  bool runUp() const { return rushed; }                // on the way that began with a run-up
  int need() const { return keepMm + int(v * (tight ? 800 : rollMs)); }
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
  // `taken` is this device's own clock when the picture was taken.
  void look(uint32_t now, uint32_t taken, int left, int mid, int right) {
    if (now - taken >= eyeFresh || (eyed && int32_t(taken - eyeAt) <= 0)) return;
    for (int i = 0; i < 3; ++i) eyeThen[i] = eye[i];
    thenAt = eyeAt;
    eye[0] = left; eye[1] = mid; eye[2] = right;
    eyeAt = taken;
    eyed = true;
    fresher = true;
  }
  bool looks(uint32_t now) const { return eyed && now - eyeAt < eyeFresh; }
  // Free floor on the way it is going, less what it drove since the picture.
  bool same(uint32_t now, int f) const { return same(now, f, eye[1], eyeAt); }
  bool same(uint32_t now, int f, int e, uint32_t at) const {
    return !tight && f < 1200 && measures(now, f, e, at);
  }
  // Pictures come in steps of 100 mm and may be a little short: near a wall up to about 15 cm nearer is the same thing.
  bool measures(uint32_t now, int f, int e, uint32_t at) const { return (e + (f < 450 ? 100 : 0) - int(v * (now - at))) * 10 >= f * 7; }
  int ahead(uint32_t now, int f = open_) const {
    if (!looks(now)) return RoamRange::open;
    const int room = ahead(now, f, eye, eyeAt);
    // One picture that is suddenly short is often wrong. What is really near stops it at once, the rest must be seen twice.
    if (room < 300 + int(v * 850) || eyeThen[1] < 0 || now - thenAt >= eyeFresh) return room;
    const int then = ahead(now, f, eyeThen, thenAt);
    return then > room ? then : room;
  }
  int ahead(uint32_t now, int f, const int* seen, uint32_t at) const {
    int e = seen[1];
    // The laser sees the same thing, and measures better: its distance counts. A nearer one is a thing it misses.
    if (same(now, f, e, at)) e = f + int(v * (now - at));
    if (turning()) {                    // it does not always turn, so straight on still counts
      const int s = seen[steer == 1 ? 0 : 2];
      // Near a wall both sides end at the same wall, which the laser measures better.
      if (s < e && !(same(now, f, seen[1], at) && f < 600 && measures(now, f, s, at))) e = s;
    }
    return e - int(v * (now - at));
  }
  // The side with clearly more room when straight on is short, -1 for no opinion.
  int side(uint32_t now) const {
    if (!looks(now) || eye[1] >= 1500) return -1;
    const int best = eye[0] >= eye[2] ? 0 : 2;
    return eye[best] >= eye[1] + 100 ? (best ? 2 : 1) : -1;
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
  int step(uint32_t now, RoamRange front, RoamRange rear, bool rearFault = false, bool shaken = false,
           float yawRate = 0,                 // degrees a second, to the left
           float shake = -1, bool tipped = false) {
    if (over) return 0;
    jitters = shake < 0 || shake >= rollsG;
    if (shake < 0 || shake < rollsG) rollsAt = now;
    else {
      shookAt = now;
      if (phase != Rest) jittered = true;
    }
    if (shake < 0 || shake > standsG) standsAt = now;
    const uint32_t dt = now - last;
    // It stands until the first leg: what the gyroscope shows then is its error, not a turn.
    if (!legNumber) {
      zeroSum += yawRate * dt;
      zeroMs += dt;
    } else if (zeroMs && dt < 100) {
      // A large one means that it still turned then, or was carried. What is left below 4 is drift.
      const float zero = zeroSum / zeroMs, rate = yawRate - (zero < 4 && zero > -4 ? zero : 0);
      if (rate > 4 || rate < -4) turned += rate * dt / 1000;
    }
    last = now;
    if (powered && (rolling || poweredMs >= 300 || v > .05f || slides)) v += ((rushing || (rush && phase == Back)) && gain < .0015f ? .0015f : gain) * dt;      // it needs that long to start
    if (!powered) v -= loss * dt;
    if (v < 0) v = 0;
    path += v * dt;
    if (powered) poweredMs += dt;
    if (rear.at != rearAt) {
      rearAt = rear.at;
      for (int i = 0; i < 7; ++i) echo[i] = echo[i + 1];
      echo[7] = rear.mm == RoamRange::open ? -2 : rear.mm;
    }
    int f = now - front.at < fresh ? front.mm : -1;
    if (shaken && !shook) {
      frontKnown = f > 0;
      // Its rear wheels at the edge of a mat jolt and tip it: once more the same way, then that way is
      // shut. Not when it was backing off what it had climbed ahead. The tipping may show later than the jolt.
      backOn = false;
      jolted = phase == Back && !backTried && !offAhead;
      bump(now, f > 0 ? f : RoamRange::open, tipped);
    }
    if (shaken && tipped && jolted) {
      jolted = false;
      backOn = backTried = true;
    }
    if (shaken && tipped && way == Forward) offAhead = true;
    if (shaken && tipped && !hitBehind) {      // it began to climb what is ahead: never on before it has backed off
      if (pushOn) rush = ramp && !tight;
      pushOn = false;
      climbed = wantBack = true;
    }
    shook = shaken;
    if (over) return 0;
    const bool blind = f < 0 || now - rear.at >= fresh || rearFault;
    if (blind) {
      powered = false;
      if (now - goodAt >= 1500) finish("range_lost");
      return 0;
    }
    goodAt = now;
    if (shaken) {                       // for 1 s after the last knock; longer means it is being handled
      powered = false;
      if (now - bumpAt >= 3000) finish("impact");
      return 0;
    }
    if (front.at != frontAt) {
      frontAt = front.at;
      if (f != RoamRange::open) meter(now, f);
    }
    // One missed answer does not clear away what was near a moment ago.
    // Closer than it can measure also looks like nothing: only backing off clears that away.
    if (phase == Back && poweredMs >= 600 && nearMm < 150) nearMm = -1;
    // In a tight spot the same thing stayed in view all along and hardly came or went: not fast yet.
    if (tight && phase == Forward && !rolling && now - validAt < 150 && ref > 0 && refAt == phaseAt && v > .3f) v = .3f;
    if (f == RoamRange::open && nearMm > 0 && (now - validAt < 400 || nearMm < 150)) f = nearMm;
    if (phase != Rest && (turned - legTurn > 5 || turned - legTurn < -5)) {      // it turns, so it is not held
      legTurn = turned;
      refAt = now;
    }
    // Only a real turn proves that it is free: a car that is held may still rock.
    if (turned - freeTurn > 10 || turned - freeTurn < -10) {
      freeTurn = turned;
      stuck = 0;
    }
    const bool was_on = powered;
    if (phase == Rest) rest(now, f);
    else if (phase == Forward) forward(now, f);
    else back(now, f);
    if (over) powered = false;
    if (powered != was_on) switchedAt = now;
    if (!powered) return 0;
    const int turn = turning();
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
      if (phase == Rest && seen < .04f && seen > -.04f) v = 0;      // it stands
      if (phase != Rest && seen > v) {
        v = seen;
        if (powered && rolling) gain = gain * 1.15f < gainMost ? gain * 1.15f : gainMost;
      } else if (phase == Forward && rolling && !steer && seen > 0 && now - movedAt >= 300) {
        const float real = seen * 1.2f + .1f;           // straight on, the front range knows better
        if (real < v) {
          const float less = real / v > .6f ? real / v : .6f;
          if (powered) gain = gain * less > gainLeast ? gain * less : gainLeast;
          v = real;
        }
      }
      meterMm = f;
      meterAt = now;
    }
    nearMm = f < 1500 ? f : -1;
    validAt = now;
    if (ref < 0 || f - ref >= 80 || ref - f >= 80) {      // more than a shaky reading
      ref = f;
      refAt = seenAt = now;
      held = 0;
    }
  }
  // The relays are not switched for the speed limit more often than this. No stop waits for it.
  bool settled(uint32_t now) const { return now - switchedAt >= 100; }
  // Full force only until it must have started, seen or not.
  bool starting() const { return !rolling && v < .4f && poweredMs < (gain > .001f ? 700u : 1000u); }
  // It is held but nothing changes ahead. With nothing in reach this takes longer to tell.
  bool stands(uint32_t now) const {
    if (felt() && powered && now - switchedAt >= 900 && now - standsAt >= 600) return true;      // pushed, and nothing jitters
    if (now - seenAt >= 8000) return true;
    return now - refAt >= (now - validAt < 500 ? 1500u : 6000u) && now - phaseAt >= 1500;
  }
  void newLeg(uint32_t now) {
    ++legNumber;
    leg() = Leg();
    leg().number = legNumber;
    leg().start = now;
    leg().phase = phase;
    leg().steer = rolling || tight ? steer : 0;
  }
  void enter(Phase next, uint32_t now, int f, Why why) {
    endLeg(why);
    if (next != Forward) rushing = rushed = false;
    probing = false;
    phase = next;
    phaseAt = refAt = seenAt = now;
    legTurn = turned;
    from = ref = f == RoamRange::open ? -1 : f;
    meterMm = -1;
    rolling = powered = false;
    poweredMs = movedAt = 0;
    path = bentAt = 0;
    if (next != Rest) {
      way = next;
      newLeg(now);
    }
  }
  void nowRolling(uint32_t now, bool seen) {
    if (rolling) return;
    rolling = true;
    // The first 60 mm from rest, seen 130 ms late: it cannot be faster yet, whatever was held.
    const float most = seen ? .3f + gain * 200 : .1f + gain * 400;
    if (v > most) v = most;
    if (rushing && felt() && v > .3f) v = .3f;      // it stood, and rolls since about 0.2 s
    movedAt = now;
    leg().rolled = uint16_t(now - phaseAt);
    if (steer) {                        // the straight start is a leg of its own
      endLeg(moved);
      newLeg(now);
    }
  }
  void rest(uint32_t now, int f) {
    if (now - phaseAt < pause) return;
    if (rush && backed && felt() && int32_t(shookAt - now) > -150 && now - phaseAt < 2500) return;      // still rolling back
    settle(f);
    if (stuck > (tight ? 8 : 4) || held > 10) return finish("stuck");
    if (tight && way == Back && opens(now, f)) free();
    if (backs >= backsMost) corner(now);
    const bool canBack = (!hitBehind || backOn) && backs < (tight ? tightMost : backsMost) && !(thing() && echo[7] < (tight ? 220 : 400));
    // One push back, no more: if that did not free it, or there is no room for it, a person has to look.
    if (climbed && (!canBack || (way == Back && !backOn))) return finish(hitBehind ? "impact" : "no_room");
    // Unknown floor behind and nothing seen there: a short, slow try. A knock is felt.
    const bool shut = looks(now) && eye[1] < (tight ? 300 : 350) && canBack;
    if ((!tight || peeks < 5) && f >= (tight ? 350 : canBack ? space(now).start : space(now).least) && !climbed && !(wantBack && canBack) && !shut) {
      if (way == Back && wonder && !pushOn && !rush && doubts(now, f, ahead(now, f))) {
        if (probe(now, f, ahead(now, f))) return;
        if (now - phaseAt < 2000) return;             // it may still roll: a moment more
      }
      wonder = false;
      if (way == Back) {                // the other way it keeps rolling, faster than it thinks
        coast = v;
        coastAt = now;
        v = 0;
      }
      slides = false;
      enter(Forward, now, f, none);
      steer = started ? nextSteer : 0;              // the first one straight: it learns its speed
      if (side(now) >= 0) steer = side(now);
      if (tight) {
        steer = out;
        ++peeks;                        // forward again and again without backing gets nowhere
      }
      started = true;
      crossing = pushOn;
      rushing = rush && backed && !tight && rushFree(now, f);
      rush = backed = false;
      rushed = rushing;
      if (pushOn || rushing) steer = 0;
      steerUntil = now + 2500 + roll(2000);
      return;
    }
    if (!canBack && !tight) return corner(now);      // little room both ways: try to turn round before giving up
    if (!canBack) return finish("no_room");
    again = backOn;
    wantBack = backOn = false;
    if (behind < 200) behind = 200;
    if (rush) ++rushes;
    if (rush && behind < came) behind = came;
    ++backs;
    if (tight) peeks = 0;
    if (tight && backs % 6 == 0) {      // this side hardly turns it: try the other one
      const float more = turned - turnedThen;
      if (more < 25 && more > -25) out = 3 - out;
      turnedThen = turned;
    }
    goal = 900 + int(roll(600));
    if (f != RoamRange::open && goal < f + 300) goal = f + 300;     // away from what it did not see
    // A forward push that never got it rolling did not brake it either: it may still roll back.
    if (way != Back) v = pushed && coast > loss * (now - coastAt) ? coast - loss * (now - coastAt) : 0;
    slides = way != Back && (v > 0 || (pushed && coast > .15f && now - coastAt < 1200));      // then the push works from its first moment
    enter(Back, now, f, none);
    backed = false;
    steer = tight ? 3 - out : rush || wonder ? 0 : 1 + int(roll(2));          // BR swings the nose to the left
  }
  // Floor known to be free behind: what the last leg added or took, measured once it stands.
  void settle(int f) {
    const bool seen = wasFrom > 0 && f != RoamRange::open;
    if (was == Forward && seen && wasFrom > f) behind += wasFrom - f;
    if (was == Back) {
      const int gone = seen ? f - wasFrom : guess;
      behind -= gone > (tight ? 100 : 300) ? gone : tight ? 100 : 300;            // its nose has turned, so never less than this
    }
    was = Rest;
    behind = behind > 1000 ? 1000 : behind < 0 ? 0 : behind;
  }
  void turnBack(uint32_t now, int f, Why why) {
    // Blocked again and again while looking much the same way: it goes to and fro on one spot.
    if (turned - hopTurn > 60 || turned - hopTurn < -60) hops = 0;
    if (!hops) hopTurn = turned;
    ++hops;
    if (!tight && hops >= hopsMost) corner(now);
    was = Forward;
    pushed = !rolling;
    wasFrom = from;
    enter(Rest, now, f, why);
    pause = 200;                        // then it backs up, which also brakes
    wantBack = true;
  }
  // Let go and not jittering any more: it stands, whatever the estimate says.
  bool quiet(uint32_t now) const { return !powered && now - switchedAt >= 200 && now - standsAt >= 100; }
  // Pushed long enough, and it never moved: no second try.
  bool vain(uint32_t now) const { return !rolling && poweredMs >= 600 && quiet(now); }
  // Room for a push long enough to move it, 200 ms, and for rolling out of it. Shorter ones only click the relays.
  int pushRoom() const { return 150 + int(v * pushMs + gain * pushMs * (pushMs / 2 + rollMs)); }
  // Only once it stands: the estimate of its speed may be far too low. And only with an accelerometer that did tell
  // rolling from standing in this run, and a laser reading of this moment to measure the way by.
  bool doubts(uint32_t now, int f, int room) const {
    return !(probing || tight || crossing || rushing || rushed || offAhead || !looks(now) || f == RoamRange::open ||
        now - validAt >= 150 || room > probeFar || f < room + probeMore || probes >= probesMost ||
        probeHits >= probeHitsMost || (probes && now - probeAt < probeEvery));
  }
  bool probe(uint32_t now, int f, int room) {
    if (!doubts(now, f, room) || room < probeNear || eye[1] < probeNear || !quiet(now) || !jittered) return false;
    ++probes;
    if (leg().end) newLeg(now);
    endLeg(doubted);
    enter(Forward, now, f, none);
    probing = true;
    probeAt = now;
    probeFrom = probeLast = f;
    probeSeen = now;
    probeGoal = room + probeBehind;
    v = 0;
    steer = shorts = idle = 0;
    return true;
  }
  // Small steps: it pushes until it moves, lets go, and pushes again once it stands. The laser alone measures the way.
  // A push ends on whatever tells first that it moves: the jitter, the laser or the estimate.
  void probeOn(uint32_t now, int f) {
    if (f == RoamRange::open && now - validAt < 600) {      // one missed answer: it waits for the next
      powered = false;
      return;
    }
    const int step = probeLast - f, most = 60 + int(.4f * (now - probeSeen)), gone = probeFrom - f;
    // Something new in the beam, or the thing the laser saw all along. Only what stands about where the camera said counts.
    if (f < 200 || step > most) return turnBack(now, f, probeFrom - probeLast + f < probeGoal + 100 ? near : seenAhead);
    if (f == RoamRange::open || step < -most || now - phaseAt >= probeMs || now - refAt >= 3000) return turnBack(now, f, seenAhead);
    if (now == validAt) {
      probeLast = f;
      probeSeen = now;
    }
    // Behind the place, and two pictures see nothing near any more, or what the laser measures too: then it called that
    // too near. It often measures short, so while it still sees something else, that may stand a little further on.
    const bool clear = eye[1] >= 500 && eyeThen[1] >= 500,
               agree = measures(now, f, eye[1], eyeAt) && measures(now, f, eyeThen[1], thenAt);
    if (gone >= probeGoal && looks(now) && now - thenAt < 2 * eyeFresh && (clear || agree)) {
      enter(Rest, now, f, passed);      // it stands first, then goes on as from any stand
      pause = 600;
      stuck = held = backs = peeks = hops = nextSteer = 0;
      return;
    }
    const uint32_t on = now - switchedAt;
    if (poweredMs && (now - rollsAt >= 60 || probePush - f >= 25)) {
      if (!leg().rolled) leg().rolled = uint16_t(now - phaseAt);
      idle = -1;                        // this push did move it, also when that shows only after it let go
    }
    if (powered) {
      if (on >= 100 && (now - rollsAt >= 220 || probePush - f >= 40 || v >= .35f || on >= 750)) powered = false;
    } else if (poweredMs == 0 || (on >= 350 && !jitters)) {
      if (poweredMs && ++idle >= 3) {   // three times in a row: it is held
        ++stuck;
        ++held;
        ++probeHits;
        return turnBack(now, f, stood);
      }
      v = 0;
      poweredMs = 0;                    // each push needs its time to start, see step()
      probePush = f;
      powered = true;
    }
  }
  void forward(uint32_t now, int f) {
    const bool seen = f != RoamRange::open;
    if (probing) return probeOn(now, f);
    if (seen && (from < 0 || f > from)) from = f;
    const int gone = seen && from > 0 ? from - f : 0;
    if (gone >= rolledMm || (poweredMs >= 250 && now - rollsAt >= 200) ||
        (!seen && !felt() && poweredMs >= (gain > .001f ? 650u : 900u))) nowRolling(now, seen);
    if (crossing && rolling && now - movedAt >= 500) pushOn = crossing = false;      // it went on over what shook it
    if (gone >= 200) {
      stuck = held = 0;
      if (!tight) backs = peeks = 0;
    }
    // Out of the tight spot: with nothing to measure against, the estimate and the picture tell.
    const bool round = turned > 60 || turned < -60;
    if (tight && round && (gone >= 500 || (!seen && rolling && path >= 900 && (!looks(now) || eye[1] >= 900)))) free();
    // With nothing to measure against only the estimate tells; it does not clear `stuck`.
    if (!tight && !seen && rolling && path >= 600) backs = peeks = 0;
    if (gone >= 200 || (rolling && now - movedAt >= 1000)) hitBehind = false;
    if (f < (tight ? 250 + int(v * 600) : space(now).turn)) return turnBack(now, f, near);
    const int room = ahead(now, f);
    // Straight at something the laser measures it goes on to closeMm; what only the camera sees keeps more.
    const int seenRoom = looks(now) && !(same(now, f) && room >= f - 20) ? room - eyeKeepMm : room;
    const int left = seenRoom < f ? seenRoom : f;
    if (fresher) {                      // one odd picture stops nothing, unless it is really near
      fresher = false;
      shorts = room < 130 + int(v * 300) ? shorts + 1 : 0;
    }
    if (tight && backs >= 6 ? room < 300 + int(v * 400) : shorts >= 2 || room < 100 + int(v * 250)) {
      shorts = 0;
      const bool doubt = doubts(now, f, room);
      if (!tight && ++peeks > peeksMost) corner(now);      // again and again without getting anywhere
      turnBack(now, f, seenAhead);
      wonder = doubt && !tight;           // straight back a little, to look at the same place from a stand
      return;
    }
    // It stands and there is no room to go on: that is the end of this way, not a car that is held.
    if (!powered && v <= 0 && poweredMs > 0 && now - switchedAt >= 400 && left < need() + (same(now, f) ? 20 : 100)) {
      if (probe(now, f, room)) return;
      return turnBack(now, f, room < f ? seenAhead : near);
    }
    // One that never jittered on this way tells nothing by being still: then the estimate goes on counting.
    const bool told = !felt() || int32_t(shookAt - phaseAt) > 0;
    if (poweredMs > 0 && !vain(now) && quiet(now) && (!rolling || told)) {
      if (told) v = 0;
      // From standing it needs up to 0.6 s of pushing: with room for that it starts anew, else this way is done.
      // Straight at something the laser measures a careful one is enough: it is cut as soon as it must.
      const bool measured = !tight && looks(now) && same(now, f) && room >= f - 20;
      if (!rolling || left < (measured ? 200 : tight ? 300 : space(now).start)) {
        if (probe(now, f, room)) return;
        return turnBack(now, f, room < f ? seenAhead : near);
      }
      rolling = false;                  // a push that was cut before it moved is not tried twice
      rushing = false;
      poweredMs = 0;
      from = seen ? f : -1;
    }
    if (vain(now) || stands(now)) {
      ++stuck;
      ++held;
      if (now - validAt < 150) gain = gain * .6f > gainLeast ? gain * .6f : gainLeast;      // too weak for such short pushes
      return turnBack(now, f, stood);
    }
    // Something ahead: first round it on the side with more room, else on any side. Only then back.
    int better = side(now);
    const bool blocked = f < 1300 || (looks(now) && eye[1] < 1000);
    if (better < 0 && blocked && looks(now)) better = steer ? steer : 1 + int(roll(2));
    const bool turnNow = better >= 0 && better != steer && now - turnedAt >= (steer ? 500u : 0u);
    if (rushing && ((rolling && now - movedAt >= 1500) || !rushFree(now, f, 800))) rushing = false;
    if (rolling && !tight && !rushing && (turnNow || int32_t(now - steerUntil) >= 0)) {
      const int next = better >= 0 ? better : roll(2) ? 0 : int(roll(3));
      steerUntil = now + 1500 + roll(2500);
      turnedAt = now;
      if (next != steer) {
        steer = next;
        bentAt = path;
        endLeg(steered);
        newLeg(now);
      }
    }
    const float most = tight ? .4f : seen || rushing ? fast : blindFast,
                least = most - pushMs * gain < .1f ? .1f : most - pushMs * gain;
    // Too near always cuts at once; only the speed limit waits for the relays.
    const int stop = need() - (tight || !bold(now) ? 0 : keepMm - closeMm);
    if (powered && rushing) powered = left >= stop && (rolling ? v < rushFast : poweredMs < rushMs);
    else if (powered) powered = left >= stop && (starting() || v < most || (v < most + .1f && now - switchedAt < pushMs) || !settled(now));
    else if (rushing && rolling) powered = settled(now) && v < rushFast - .15f && left >= stop + 150;      // on up to it, not coasting
    else powered = settled(now) && v <= least && (!poweredMs || jitters) && left >= stop + (poweredMs ? pushRoom() : space(now).back);
  }
  void back(uint32_t now, int f) {
    const bool seen = f != RoamRange::open;
    if (seen && (from < 0 || f < from)) from = f;
    const int gone = seen ? f - from : int(path);
    // Early on, what jitters may still be the way it came; a knock then was ahead, see bump().
    if (seen && gone >= rolledMm) nowRolling(now, true);
    else if (!seen && poweredMs >= 500 && now - rollsAt >= 200) nowRolling(now, false);
    else if (!seen && !felt() && poweredMs >= 900) nowRolling(now, false);
    if (rolling && now - movedAt >= 500) backTried = offAhead = again = false;      // it got over it, or well off it
    // Not seen to move: it stands, or the front has nothing to measure against.
    const bool still = !rolling && (vain(now) || poweredMs >= 1800 || now - phaseAt >= 3000);
    // Nothing looks behind but one narrow range, which misses chair legs: not far beyond known floor.
    const bool used = rolling && gone + v * 850 >= behind + (tight ? 200 : rearClear() ? 700 : 200);
    if (now - rollsAt >= 200 && (seen ? gone >= rolledMm : poweredMs >= 250)) climbed = false;      // held, it does not shake
    const bool close = thing() && echo[7] < (tight ? 200 + int(v * 900) : need() + 150);
    const bool opened = tight && rolling && path >= 250 && looks(now) && eye[1] >= 1200;
    if (!still && !used && !close && !opened && !(seen && f >= goal) && !(rolling && now - movedAt >= (tight ? 1500 : rush ? 2000 : 900)) && !(rush && gone + int(v * 400) >= (seen ? 300 : 500)) && !(wonder && gone + int(v * 400) >= 250)) {
      const float most = tight || again ? .4f : slow;
      powered = powered ? starting() || v < most || now - switchedAt < pushMs : settled(now) && (starting() || v < most - pushMs * gain);
      return;
    }
    if (still) { ++stuck; ++held; v = 0; }
    // BR swings the nose to the left, so go on with FL: the other way round.
    nextSteer = !rolling ? 0 : steer ? 3 - steer : 1 + int(roll(2));      // straight back was for a run-up: without one, round it
    backed = rolling && gone + int(v * 400) >= (seen ? 250 : 400);      // room for the run-up
    was = still ? Rest : Back;
    wasFrom = from;
    guess = gone + int(v * 850);
    enter(Rest, now, f, still ? stood : close ? rearNear : used ? floorUsed : moved);
    pause = tight ? 500 : 600;
  }
  // Something was hit. It goes back the way it came, never again the way it was hit.
  void bump(uint32_t now, int f, bool tipped) {
    bumpAt = now;
    wonder = false;
    if (++bumps >= bumpsMost) return finish("impact");
    // Rolling forward with room ahead: perhaps a sill or the edge of a mat. It tries that way once more.
    const bool sill = phase == Forward && rolling && !crossing && !probing && !tipped && !tight && f >= 600 && (!looks(now) || eye[1] >= 500);
    // Backing that had only just begun was still the brake: what it hit is ahead.
    const bool behindIt = way == Back && f >= 200 && !(phase == Back && !rolling && poweredMs < 500);
    if (phase == Forward && rushed) rushes = rushesMost;
    if (probing) ++probeHits;
    ramp = phase == Forward && !probing && rolling && !tight && rushes < rushesMost && frontKnown && rushFree(now, f);
    rush = ramp && !sill;
    came = !ramp || steer ? 0 : path - bentAt < 1600 ? int((path - bentAt) / 2) : 800;      // straight up to it; the estimate is high, so half
    if (phase == Back) {
      nextSteer = rolling && steer ? 3 - steer : 0;
      was = rolling ? Back : Rest;
      wasFrom = from;
      guess = int(path);
      enter(Rest, now, f, bumped);
    } else if (phase == Forward) {
      turnBack(now, f, bumped);
    }
    powered = false;
    pause = 600;
    pushOn = sill;
    wantBack = !behindIt && !sill;
    hitBehind = behindIt;                // hit ahead: the way back is the better one again
    if (behindIt) behind = 0;
  }
  bool rushFree(uint32_t now, int f, int least = rushOpen) const {
    return f >= (least < rushFront ? least : rushFront) && looks(now) && eye[1] >= least && eyeThen[1] >= least && now - thenAt < 2 * eyeFresh;
  }
  // rush: back off for a run-up; rushing: on it; ramp: what it hit may be one.
  bool rush = false, rushing = false, ramp = false, rushed = false, backed = false, frontKnown = false;
  int rushes = 0, came = 0;
  bool wonder = false;                  // about to begin a slow try
  bool jittered = false;                // in this run the accelerometer did show it rolling
  int probeFrom = 0, probeLast = 0, probeGoal = 0, probePush = 0, idle = 0;
  uint32_t probeAt = 0, probeSeen = 0;
  float bentAt = 0;                     // `path` when it last steered
  uint32_t shookAt = 0;                 // last jitter as when rolling
  bool jitters = true;                  // as when rolling, or there is no accelerometer to tell
  float zeroSum = 0;
  uint32_t zeroMs = 0;
  bool jolted = false, backOn = false, backTried = false, again = false;
  bool pushOn = false, crossing = false, fresher = false;
  int shorts = 0;
  uint32_t rollsAt = 0, standsAt = 0;   // last time it did not jitter as when rolling, and last time it did more than when held
  bool felt() const { return last - rollsAt >= 200 || last - standsAt >= 200; }
  int held = 0;                         // like stuck, but no turn clears it: the gyroscope may be wrong
  uint32_t seenAt = 0;                  // the front range last changed
  float coast = 0;                      // speed it had backwards when the last forward push began
  uint32_t pause = 600, bumpAt = 0, turnedAt = 0, switchedAt = 0, coastAt = 0;
  Phase way = Rest;                     // the last way it was driven
  bool shook = false, hitBehind = false, climbed = false;
  Phase was = Rest;
  int wasFrom = -1, guess = 0;
  bool wantBack = false, pushed = false, slides = false;
};
