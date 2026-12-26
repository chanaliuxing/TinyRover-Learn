// The rover-timed step against the real Gate. No hardware.
#include "../firmware/cores3/TinyRover/Gate.h"
#include <cassert>
#include <string>
using S = std::string;
static Gate g;
static Data d;
static void sense(uint32_t t, int front = 900, int rear = 900) {
  d.ok = true; d.imuAt = t; d.front = Distance(front, t); d.rear = Distance(rear, t);
}
static void ready() { g = Gate(); d = Data(); sense(1000); g.beat(1000); assert(g.mode == WEB_BENCH); }
static S step(int a, uint32_t ms, uint32_t now, uint32_t gesture = 1, uint32_t seen = 0) {
  return g.stepWeb(g.arm, gesture, a, ms, seen ? seen : now - 50, now, d);
}
// Returns the moment the output went off.
static uint32_t run(uint32_t from, uint32_t beatsUntil) {
  for (uint32_t t = from;; t += 3) {
    if (t < beatsUntil && (t - from) % 90 == 0) g.beat(t);
    sense(t, d.front.mm, d.rear.mm);
    g.tick(t, d);
    if (!g.moving) return t;
    assert(t < from + 1000);
  }
}
int main() {
  for (int a = 1; a <= 8; ++a) for (uint32_t ms : {50u, 150u, 300u}) {
    ready();
    assert(step(a, ms, 1000) == "accepted" && g.moving == a);
    const uint32_t off = run(1000, 2000);
    assert(off - 1000 >= ms && off - 1000 < ms + 3 && S(g.why) == "complete");
    assert(g.mode == WEB_BENCH && step(a, ms, off + 1, 2) == "busy");      // rest between steps
    sense(off + 210); g.beat(off + 210);
    assert(step(a, ms, off + 210, 1) == "stale" && step(a, ms, off + 210, 2) == "accepted");
  }
  // Nothing the host sends makes a step longer.
  ready();
  assert(step(1, 100, 1000) == "accepted");
  for (uint32_t t = 1010; t < 1100; t += 10) {
    sense(t); g.beat(t);
    assert(S(g.holdWeb(g.arm, 1, 1, t, d)) == "busy" && step(1, 300, t, 1) == "busy" && step(1, 300, t, 2) == "busy");
  }
  sense(1100); g.tick(1100, d); assert(!g.moving);
  // Limits, old commands and commands from the future.
  ready(); assert(step(1, 49, 1000) == "invalid" && step(1, 301, 1000) == "invalid" && step(0, 100, 1000) == "invalid");
  ready(); assert(step(1, 100, 1000, 1, 700) == "stale" && step(1, 100, 1000, 1) == "stale" && !g.moving);
  ready(); assert(step(1, 100, 1000, 1, 1001) == "stale");
  ready(); assert(S(g.stepWeb(g.arm + 1, 1, 1, 100, 990, 1000, d)) == "locked");
  // Range, impact and tilt limits before and during a step.
  ready(); sense(1000, 349); assert(step(1, 100, 1000) == "front_close" && step(5, 100, 1000, 2) == "front_close");
  ready(); sense(1000, -1); assert(step(1, 100, 1000) == "front_unknown");
  ready(); sense(1000, 900, 299); assert(step(2, 100, 1000) == "rear_close");
  ready(); sense(1000, 900, -1); assert(step(7, 100, 1000) == "rear_unknown" && !g.moving);
  for (int what = 0; what < 5; ++what) {
    ready();
    const uint32_t arm = g.arm;
    assert(step(what == 1 ? 2 : 1, 300, 1000) == "accepted");
    sense(1050);
    if (what == 0) d.front.mm = 349;
    if (what == 1) d.rear.mm = 299;
    if (what == 2) d.front.mm = -1;
    if (what == 3) d.hit = true;
    if (what == 4) d.tilt = true;
    g.tick(1050, d);
    assert(!g.moving && g.mode == LOCK && g.arm != arm);
  }
  // STOP, release, a lost link and stale sensors all end it early.
  ready(); step(1, 300, 1000); g.stop(1020, "stop"); assert(!g.moving && !g.stepping);
  ready(); step(1, 300, 1000); assert(S(g.releaseWeb(g.arm, 1, 1020)) == "released" && !g.moving && !g.stepping);
  ready(); step(1, 300, 1000); g.reset(1020); assert(!g.moving);
  ready(); g.beat(1000); sense(1200); assert(step(1, 300, 1200) == "accepted"); assert(run(1200, 0) <= 1303 && S(g.why) == "link_timeout");
  ready(); step(1, 300, 1000); g.tick(1121, d); assert(!g.moving && g.mode == LOCK);
  // A normal hold afterwards still needs renewal and still ignores ranges.
  ready(); step(1, 100, 1000); run(1000, 2000); sense(1400, 100); g.beat(1400);
  assert(S(g.holdWeb(g.arm, 2, 1, 1400, d)) == "accepted");
  g.beat(1590); g.tick(1599, d); assert(g.moving);
  g.tick(1600, d); assert(!g.moving && S(g.why) == "hold_timeout");
}
