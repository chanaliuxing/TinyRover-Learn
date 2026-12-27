// V23 physical-command contract: no radios, GPIO or live sensors.
#include "../firmware/cores3/TinyRover/Gate.h"
#include <cassert>
#include <cstdio>
#include <string>
using Text = std::string;

struct Rig {
  Gate g;
  Data d;
  uint32_t now;
  explicit Rig(int front, int rear, uint32_t start = 1200) : now(start) {
    d.ok = true;
    d.az = 1;
    d.frontStatus = 0;
    d.rearStatus = 11;
    d.imuAt = now;
    d.front = Distance(front, now);
    d.rear = Distance(rear, now);
    g.beat(now);
  }
  Text begin(int test = 0, unsigned seed = 7) {
    return g.roamWeb(g.arm, 1, 30000, now, seed, now, d, test);
  }
  void tick(uint32_t ms = 66) {
    now += ms;
    d.front.at = d.rear.at = d.imuAt = now;
    g.beat(now);
    if (g.mode == ROAM) g.roamWeb(g.arm, 1, 0, now, 0, now, d);
    g.tick(now, d);
    assert(g.moving != 3 && g.moving != 4);
    assert((bits[g.moving] & 3) != 3 && (bits[g.moving] & 12) != 12);
  }
  void start(int test = 0, unsigned seed = 7) {
    assert(begin(test, seed) == "accepted");
    for (int i = 0; i < 20 && !g.moving; ++i) tick();
    assert(g.moving == 1 || g.moving == 2);
  }
  void advance(int delta) {
    d.front.mm -= delta;
    d.rear.mm += delta;
    tick();
  }
  void stopped(const char* why) {
    assert(g.mode == LOCK && !g.moving && g.roam.over && Text(g.roamWhy) == why);
    for (int i = 0; i < 80; ++i) tick();
    assert(!g.moving && Text(g.roamWhy) == why);
  }
};

static void rangeGuards() {
  // Synthetic incidents from V22. Neither an invalid return nor the alternating
  // floor echo permits even a single reverse tick.
  for (int status : {-1, 0, 4, 6, 9, 11}) for (int mm : {-1, 0, 29, 900, 2001}) {
    if (mm == 900 && status == 11) continue;
    Rig r(450, mm);
    r.d.rearStatus = status;
    assert(r.begin() == "range_lost" && !r.g.moving);
  }
  for (int status : {-1, 0, 2, 7}) for (int mm : {-1, 0, 39, 1500, 4001}) {
    if (mm == 1500 && status == 0) continue;
    Rig r(mm, 900);
    r.d.frontStatus = status;
    assert(r.begin() == "range_lost" && !r.g.moving);
  }
  Rig bounce(450, 170);
  assert(bounce.begin() == "accepted");
  for (int i = 0; i < 65; ++i) {
    bounce.d.rear.mm = i % 2 ? 170 : 260;
    bounce.tick();
    assert(!bounce.g.moving && !bounce.g.number);
  }
  assert(Text(bounce.g.roamWhy) == "settle_timeout");
  Rig abrupt(450, 900);
  abrupt.start();
  assert(abrupt.g.moving == 2);
  abrupt.d.rear.mm = 180;
  abrupt.tick(3);
  abrupt.stopped("rear_close");
  for (bool back : {false, true}) for (int fault = 0; fault < 7; ++fault) {
    Rig r(back ? 450 : 2000, 1500);
    r.start();
    Distance& beam = back ? r.d.rear : r.d.front;
    const char* why = "range_lost";
    if (fault == 0) beam.mm = -1;
    if (fault == 1) (back ? r.d.rearStatus : r.d.frontStatus) = 7;
    if (fault == 2) beam.at = r.now - 220;
    if (fault == 3) beam.at = r.now + 1;
    if (fault == 4) { r.d.hit = true; why = "impact"; }
    if (fault == 5) { r.d.tilt = true; why = "tilt"; }
    if (fault == 6) { r.d.imuAt = r.now - 120; why = "imu_stale"; }
    r.g.tick(r.now, r.d);
    if (fault == 4) assert(r.g.roam.leg().flags & Roam::impact);
    r.stopped(why);
  }
}

static void sixActions() {
  for (int test : {-1, 3, 4, 9}) {
    Rig r(2300, 1500);
    assert(r.begin(test) == "invalid" && !r.g.moving);
  }
  for (int test : {1, 2, 5, 6, 7, 8}) {
    const bool back = bits[test] & 2;
    Rig r(2300, back ? 1900 : 800, 0xfffffe00U); // timer wrap
    r.start(test);
    assert(r.g.moving == (back ? 2 : 1));
    for (int i = 0; i < 4; ++i) r.advance(back ? -15 : 15);
    assert(r.g.moving == test && r.g.roam.legNumber == 2);
    const auto& start = r.g.roam.log[1];
    const auto& choice = r.g.roam.leg();
    assert(start.kind == 0 && start.powered == 264 && start.rolled == 264);
    assert(choice.kind == (back ? 2 : 1) && choice.drive == start.drive);
    assert(choice.on == start.end && choice.turn == (test > 2 ? 600u : 0u));
    for (int i = 0; i < 10; ++i) r.advance(back ? -15 : 15);
    assert(choice.powered == 660 && choice.flags == (Roam::progress | Roam::protocol));
    r.stopped("test_complete");
  }
  // Straight, left and right reverse are actual choices, not startup labels.
  unsigned seen = 0;
  for (int seed = 1; seed <= 64; ++seed) {
    Rig r(450, 1800);
    r.start(0, seed);
    for (int i = 0; i < 4; ++i) r.advance(-15);
    const auto& choice = r.g.roam.leg();
    assert(choice.kind == 2 && r.g.moving == (choice.steer ? 6 + choice.steer : 2));
    seen |= 1u << choice.steer;
  }
  assert(seen == 7);
}

static void settleAndRecover() {
  Rig r(2000, 1250);
  r.start();
  for (int i = 0; i < 12; ++i) r.advance(15);
  r.d.front.mm = 520;
  r.tick();
  assert(!r.g.moving && r.g.roam.leg().why == Roam::near);
  assert(r.g.roam.leg().flags & Roam::obstacle);
  const uint32_t off = r.now;
  for (int i = 0; i < 32; ++i) {
    r.d.gz = 12;
    r.tick();
    assert(!r.g.moving);
  }
  r.d.gz = 0;
  for (int i = 0; i < 5; ++i) {
    r.d.rear.mm -= 25;
    r.tick();
    assert(!r.g.moving);
  }
  r.tick();
  assert(!r.g.moving);
  r.tick();
  assert(r.g.moving == 2 && r.now - off > r.g.roamSettings.coastMs);
  for (int i = 0; i < 13; ++i) r.advance(-20);
  assert(r.d.front.mm == 780);
  r.advance(-20);
  assert(!r.g.moving);
  for (int i = 0; i < 27; ++i) { r.tick(); assert(!r.g.moving); }
  for (int i = 0; i < 5 && !r.g.moving; ++i) r.tick();
  assert(r.g.moving == 1);
  for (int i = 0; i < 4; ++i) r.advance(15);
  r.d.front.mm = 500;
  for (int i = 0; i < 40 && r.g.mode == ROAM; ++i) { r.tick(); assert(!r.g.moving); }
  r.stopped("repeated_trap");
}

static void limits() {
  Rig fast(3000, 800);
  fast.start();
  fast.advance(0);
  fast.advance(90);
  assert(fast.g.roam.rolling && fast.g.roam.v >= .68f);
  Rig restart(450, 650);
  assert(restart.begin() == "accepted");
  for (unsigned i = 0; i < 12; ++i) {
    restart.d.rear.mm = i == 10 ? 649 : 650;
    restart.tick();
    assert(!restart.g.moving);
  }
  restart.stopped("no_escape");
  Rig quiet(2100, 800);
  quiet.d.gz = 20;
  assert(quiet.begin() == "accepted");
  for (int i = 0; i < 48 && quiet.g.mode == ROAM; ++i) { quiet.tick(); assert(!quiet.g.moving); }
  quiet.stopped("settle_timeout");
  for (bool back : {false, true}) {
    for (bool speed : {false, true}) {
      Rig lower(back ? 450 : 2500, back ? 1800 : 800);
      auto& s = lower.g.roamSettings;
      if (speed) (back ? s.reverseLimit : s.forwardLimit) = 410;
      else (back ? s.reverseHold : s.forwardHold) = 600;
      lower.start();
      const auto t0 = lower.now;
      for (int i = 0; i < 12 && lower.g.moving; ++i) lower.advance(back ? -15 : 15);
      assert(!lower.g.moving && lower.now - t0 <= 666);
      if (!back) {
        // No immediate re-closure under the previous threshold.
        lower.advance(15);
        assert(!lower.g.moving);
      }
    }
  }
  Rig bad(2200, 800);
  bad.g.roamSettings.forwardLimit = 1001;
  assert(bad.begin() == "invalid");
  bad.g.roamSettings.forwardLimit = 800;
  bad.g.roamSettings.reverseHold = 3001;
  assert(bad.begin() == "invalid");
  Rig invalid(2100, 800);
  invalid.g.roamSettings.frontMm = 349;
  assert(invalid.begin() == "invalid");
  Rig cap(2100, 800);
  cap.g.roamSettings.startupMs = 500;
  cap.g.roamSettings.holdMs = 600;
  cap.start();
  for (int i = 0; i < 10; ++i) cap.advance(15);
  cap.stopped("hold_limit");
}

// Pure planner checks plus real Gate integration. No radios or actuators.
static void memoryAndRetrace() {
  RoamMemory m;
  const uint32_t t = 0xffffff00u;
  m.blocked(0, t);
  assert(m.evade(1, t+500) == 1);
  m.blocked(1, t+500);
  assert(m.evade(1, t+600) == 2);
  m.blocked(2, t+600);
  assert(m.evade(2, t+601) == -1);
  assert(m.evade(1, t+30600) == 0);
  m.push(t, 90, 1);
  m.push(t+40, 100, 2);
  m.push(t+90, 70, 0);
  assert(m.retrace(t+300, 60) == 0);
  assert(m.retrace(t+400, 10) == 2);
  assert(m.retrace(t+500, 120) == 1);
  assert(m.retrace(t+600, 70) == -1);
  for (unsigned i=0; i<40; ++i) m.push(t+i, 60, i%3);
  assert(m.count == 32 && m.retrace(t+41, 31*60) == 2);
  assert(m.retrace(t+12008, 0) == -1 && !m.count);

  Rig open(3000, 500);
  open.start();
  for (int i=0; i<8; ++i) open.advance(15);
  assert(open.g.moving == 1 && open.g.roam.memory.count == 2);
  for (int i=0; i<12; ++i) open.advance(15);
  open.d.front.mm = 900;
  open.tick();
  assert(!open.g.moving && (open.g.roam.memory.failed & 1));
  for (int i=0; i<36 && !open.g.moving; ++i) open.tick();
  assert(open.g.moving == 2);
  for (int i=0; i<10; ++i) open.advance(-20);
  for (int i=0; i<36 && !open.g.moving; ++i) open.tick();
  for (int i=0; i<4; ++i) open.advance(15);
  assert(open.g.moving == 5 || open.g.moving == 6);
  for (int fault=0; fault<3; ++fault) {
    Rig r(1200, 750);
    r.start();
    for (int i=0; i<12; ++i) r.advance(15);
    int turn = r.g.moving;
    assert(turn == 5 || turn == 6);
    // Bring the dynamic braking envelope up to the observed front range.
    r.g.roam.v = .75f;
    r.tick();
    assert(!r.g.moving && r.g.roam.memory.failed == (1u << (turn-4)));
    for (int i=0; i<36 && !r.g.moving; ++i) r.tick();
    assert(r.g.moving == 2);
    for (int i=0; i<4; ++i) r.advance(-15);
    assert(r.g.moving == turn+2 && r.g.roam.memory.count == 2);
    if (fault == 0) {
      r.d.rear.mm = 299;
      r.tick();
      r.stopped("rear_close");
    } else if (fault == 1) {
      r.d.rearStatus = 7;
      r.tick();
      r.stopped("range_lost");
    } else {
      for (int i=0; i<4; ++i) r.advance(-15);
      assert(r.g.moving == 2 && r.g.roam.memory.count == 1);
      r.g.roam.begin(r.now, 5, Roam::Settings(), 0);
      assert(!r.g.roam.memory.failed && !r.g.roam.memory.count);
    }
  }
}

int main() {
  memoryAndRetrace();
  rangeGuards();
  sixActions();
  settleAndRecover();
  limits();
  std::puts("V23 range vetoes, six motions, stops, recovery and interlocks passed");
}
