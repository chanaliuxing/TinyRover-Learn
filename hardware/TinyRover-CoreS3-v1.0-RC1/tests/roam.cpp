// Driving by itself, through the real Gate, in simulated rooms. No hardware, and no proof for the
// real car: only that the limits hold and that it keeps going.
#include "../firmware/cores3/TinyRover/LocalPad.h"
#include <algorithm>
#include <cassert>
#include <cstdio>
#include <map>
#include <random>
#include <string>
#include <vector>
using S = std::string;

struct Car {                      // straight walls and boxes, one thin beam each way
  struct Wall { float x1, y1, x2, y2; };
  std::vector<Wall> walls;
  float x = 0, y = 0, h = 0, v = 0, gain = 700, drag = 1.7f, dead = .4f, radius = 900;
  bool stuckNow = false;
  float held = 0, driven = 0, hardest = 0, hardestBack = 0;
  int heldWay = 0;
  void box(float a, float b, float c, float d) {
    walls.push_back({a, b, c, b}); walls.push_back({c, b, c, d});
    walls.push_back({c, d, a, d}); walls.push_back({a, d, a, b});
  }
  float ray(float a) const {
    float best = 1e9, dx = cosf(a), dy = sinf(a);
    for (auto& w : walls) {
      float ex = w.x2 - w.x1, ey = w.y2 - w.y1, det = dx * ey - dy * ex;
      if (fabsf(det) < 1e-6) continue;
      float t = ((w.x1 - x) * ey - (w.y1 - y) * ex) / det, u = ((w.x1 - x) * dy - (w.y1 - y) * dx) / det;
      if (t > 0 && u >= 0 && u <= 1) best = std::min(best, t);
    }
    return best;
  }
  void move(int action, float dt) {
    const int way = bits[action] & 1 ? 1 : bits[action] & 2 ? -1 : 0;
    const int side = bits[action] & 4 ? 1 : bits[action] & 8 ? -1 : 0;
    if (way != heldWay) { heldWay = way; held = 0; }
    held += dt;
    if (way && !stuckNow && (held > dead || v * way > 50)) v += way * gain * dt;
    v -= v * drag * dt * (way ? .35f : 1);
    if (fabsf(v) < 15 && !way) v = 0;
    const float d = v * dt;
    if ((d > 0 && ray(h) < d + 5) || (d < 0 && ray(h + M_PI) < -d + 5)) {
      if (d > 0) hardest = std::max(hardest, v); else hardestBack = std::max(hardestBack, -v);
      v = 0;
      return;
    }
    x += cosf(h) * d; y += sinf(h) * d; driven += fabsf(d);
    h += side * d / radius;
  }
};

struct World {
  Gate g; Data d; Car car; std::mt19937 dice{1};
  uint32_t t = 1200, seen = 1200, on = 0, silentFrom = 0, silentTo = 0;
  bool track = false, bounded = false;
  bool renew = true, echoes = false, freezeFront = false, freezeRear = false, rearError = false; int fixedFront = 0; float noise = 8;
  uint32_t run = 1, starts = 0; int before = 0;
  float r() { return std::uniform_real_distribution<float>(0, 1)(dice); }
  void sense() {
    d.ok = true; d.az = 1; d.imuAt = t;
    if (track) {
      // Synthetic positive control: repeat a measured interval along a clear
      // track. Ranges advance only with actual simulated body displacement.
      // This is not a room simulation or evidence for a physical M1 pass.
      const int mm = int(car.driven) % 900;
      if (!freezeFront && t % 66 == 0) {
        d.front = Distance(2600 - mm, t);
        d.frontStatus = 0;
      }
      if (!freezeRear && t % 72 == 0) {
        d.rear = Distance(rearError ? -1 : 800 + mm, t);
        d.rearStatus = rearError ? -1 : 11;
      }
      return;
    }
    if (t % 66 == 0 && !freezeFront) {
      const float f = car.ray(car.h);
      const int mm = int((fixedFront ? fixedFront : f) + (r() * 2 - 1) * noise);
      const bool ok = bounded ? f < 3992 : f < 3000 && r() > .03f;
      d.front = Distance(ok || fixedFront ? std::max(40, mm) : -1, t); d.frontStatus = ok || fixedFront ? 0 : 7;
    }
    if (t % 72 == 0 && rearError) { d.rear = Distance(-1, t); d.rearStatus = -1; }
    else if (t % 72 == 0 && !freezeRear) {
      const float b = car.ray(car.h + M_PI);
      const bool ok = bounded ? b < 1992 : b < 1200;
      const bool floor = echoes && !ok && r() < .85f;
      d.rear = Distance(ok ? std::max(30, int(b + (r() - .5f) * 16)) : floor ? 220 + int(r() * 110) : -1, t);
      d.rearStatus = ok || floor ? 11 : 6;
    }
  }
  void one() {
    sense();
    const bool silent = t >= silentFrom && t < silentTo;
    if (!silent && t % 90 == 0) { g.beat(t); seen = t; }
    if (!silent && renew && t % 144 == 0 && g.mode == ROAM) g.roamWeb(g.arm, run, 0, seen, 0, t, d);
    g.tick(t, d);
    car.move(g.moving, .003f);
    if (g.moving) on += 3;
    if (g.moving && !before) ++starts;
    before = g.moving;
    t += 3;
  }
  S begin(uint32_t ms = 120000, uint32_t seed = 7) {
    for (int i = 0; i < 600; ++i) one();
    return g.roamWeb(g.arm, run, ms, seen, seed, t, d);
  }
  void until(uint32_t ms) { for (uint32_t e = t + ms; t < e && g.mode == ROAM;) one(); }
};

static World room(unsigned seed, float gain = 700, bool echoes = false) {
  World w; w.dice.seed(seed); w.echoes = echoes; w.car.gain = gain;
  const float a = 2200 + 2500 * w.r(), b = 2200 + 2500 * w.r();
  w.car.box(0, 0, a, b);
  if (seed % 2) w.car.box(a * .7f, b * .1f, a * .7f + 300, b * .1f + 350);
  w.car.x = a * (.35f + .2f * w.r()); w.car.y = b * (.45f + .2f * w.r()); w.car.h = 6.28f * w.r();
  return w;
}

static World track(unsigned seed, float gain = 700) {
  World w = room(seed, gain);
  w.track = true;
  w.car.walls.clear();
  return w;
}

static World moving(unsigned seed = 3) {
  World w = track(seed);
  assert(w.begin() == "accepted");
  while (!w.g.moving && w.g.mode == ROAM && w.t < 6000) w.one();
  assert(w.g.moving);
  return w;
}
static void stays(World& w, const char* why) {      // stopped for that reason, and nothing starts it again
  assert(w.g.mode == LOCK || w.g.mode == WEB_BENCH);
  assert(!w.g.moving && S(w.g.roamWhy) == why && w.g.roam.over);
  const uint32_t key = w.g.arm - 1, n = w.g.number;
  for (int i = 0; i < 2000; ++i) {
    w.one();
    if (i % 50 == 0) w.g.roamWeb(key, w.run, 120000, w.seen, 1, w.t, w.d);   // the old run, repeated
    assert(!w.g.moving && w.g.number == n);
  }
  assert(w.g.mode == WEB_BENCH);
}
static void limits() {
  { World w = moving(); const uint32_t t0 = w.t;                 // the link goes silent
    w.silentFrom = w.t; w.silentTo = w.t + 20000; const uint32_t last = w.seen;
    w.until(20000);
    assert(w.t - last >= 2700 && w.t - last <= 3006 && w.t - t0 <= 3006 && S(w.g.roamWhy) == "link_timeout"); }
  { World w = moving(); w.silentFrom = w.t; w.silentTo = w.t + 2500;   // no new choice with stale host view
    w.until(5000); stays(w, "link_degraded"); }
  { World w = moving(); w.renew = false; w.until(20000); stays(w, "link_timeout"); }     // the page went away
  { World w = moving(); w.renew = false; const uint32_t old = w.seen, t0 = w.t;          // late words add no time
    while (w.g.mode == ROAM) { w.one(); w.g.roamWeb(w.g.arm, w.run, 120000, old, 1, w.t, w.d);
                               assert(S(w.g.roamWeb(w.g.arm, w.run, 120000, w.t + 50, 1, w.t, w.d)) != "holding"); }
    assert(w.t - t0 <= 3006); }
  { World w = moving(); w.g.reset(w.t); assert(w.g.mode == ROAM);        // the socket itself broke
    w.renew = false; w.silentFrom = 0; w.silentTo = ~0u; w.until(20000); assert(S(w.g.roamWhy) == "link_timeout"); }
  { World w = moving(); w.g.stop(w.t, "stop"); stays(w, "stop"); }
  for (int count : {1, 2}) for (int action : {-1, 0, 1, 5}) {            // any finger, new or not
    World w = moving(); LocalPad pad;
    pad.sample(w.g, w.d, w.t, 0, -1, false); assert(w.g.mode == ROAM);
    pad.sample(w.g, w.d, w.t, count, action, count == 1);
    assert(w.g.mode == LOCK && !w.g.moving);
    for (int i = 0; i < 20; ++i) { w.t += 3; w.d.imuAt = w.t; pad.sample(w.g, w.d, w.t, 1, 1, false); assert(!w.g.moving && w.g.mode == LOCK); }
    pad.sample(w.g, w.d, w.t, 0, -1, false);
    stays(w, "touch");
    pad.sample(w.g, w.d, w.t, 1, 1, true); assert(w.g.mode == LOCAL && w.g.moving == 1);   // the next touch works
  }
  { World w = moving(); w.d.hit = true; w.one(); w.d.hit = false; stays(w, "impact"); }
  { World w = moving(); w.d.tilt = true; w.one(); w.d.tilt = false; stays(w, "tilt"); }
  { World w = moving(); for (int i = 0; i < 60; ++i) { w.t += 3; w.g.beat(w.t); w.g.tick(w.t, w.d); }
    stays(w, "imu_stale"); }
  { World w = moving(); w.freezeFront = true; const uint32_t t0 = w.d.front.at;     // the front stops answering
    while (w.g.moving) w.one();
    assert(w.t - t0 <= 230); w.until(5000); assert(w.t - t0 <= 1800); w.freezeFront = false; stays(w, "range_lost"); }
  { World w = track(3); assert(w.begin(8000) == "accepted"); const uint32_t t0 = w.t; w.until(20000);
    assert(w.t - t0 >= 8000 && w.t - t0 <= 8006); stays(w, "complete"); }
  for (bool error : {false, true}) {            // the rear stops answering, or answers with an error
    World w = moving(); w.freezeRear = !error; w.rearError = error; const uint32_t t0 = w.t;
    while (w.g.moving) w.one();
    assert(w.t - t0 <= 230);
    while (w.g.mode == ROAM) { w.one(); assert(!w.g.moving); }
    assert(w.t - t0 <= 1800); w.freezeRear = w.rearError = false; stays(w, "range_lost"); }
  { World w = track(3); for (int i = 0; i < 600; ++i) w.one();            // not during a knock or a tilt
    w.d.hit = true; assert(S(w.g.roamWeb(w.g.arm, 1, 120000, w.seen, 1, w.t, w.d)) == "impact"); w.d.hit = false;
    w.d.tilt = true; assert(S(w.g.roamWeb(w.g.arm, 2, 120000, w.seen, 1, w.t, w.d)) == "tilt"); }
  { World w = moving(); const uint32_t s = w.g.roamSeen;                 // only this run is kept going
    assert(S(w.g.roamWeb(w.g.arm + 1, w.run, 120000, w.seen, 1, w.t, w.d)) == "busy");
    assert(S(w.g.roamWeb(w.g.arm, w.run + 1, 120000, w.seen, 1, w.t, w.d)) == "busy");
    w.g.roamWeb(w.g.arm, w.run, 120000, s - 500, 1, w.t, w.d); assert(w.g.roamSeen == s); }
  { World w; w.car.box(0, 0, 3000, 3000);        // rear wall, fixed front: no blind backing
    w.car.x = 900; w.car.y = 1500; w.fixedFront = 450; w.noise = 0;
    assert(w.begin() == "accepted");
    while (w.g.moving != 2 && w.g.mode == ROAM) w.one();
    assert(w.g.moving == 2);
    while (w.g.moving == 2) w.one();
    assert(!w.g.moving);
    for (int i = 0; i < 300; ++i) w.one();
    assert(w.car.x < 895 && w.car.hardestBack == 0); }
  for (float noise : {8.f, 35.f, 50.f}) for (int mm : {0, 800, 2000}) {
    World w; w.bounded = true; w.car.box(0, 0, 2200, 2200);
    w.car.x = w.car.y = 1100;
    w.car.stuckNow = true; w.noise = noise; w.fixedFront = mm;
    assert(w.begin() == "accepted");
    while (w.g.mode == ROAM) w.one();
    assert(w.g.roam.backs == 0 && w.on <= 1503 && !w.g.moving);
    assert(S(w.g.roamWhy) == "no_start" || S(w.g.roamWhy) == "settle_timeout"); }
  // Reliable stillness no longer triggers repeated blind backing.
  { World w = track(3); w.car.stuckNow = true; assert(w.begin() == "accepted");
    w.until(10000);
    assert(w.on && w.on <= 1503 && w.g.roam.backs == 0);
    stays(w, "no_start"); }
  { World w = track(3); w.begin(); const uint32_t a = w.g.arm;            // refusals
    assert(S(w.g.roamWeb(a, 1, 120000, w.seen, 1, w.t, w.d)) != "accepted");
    w.g.stop(w.t, "stop"); for (int i = 0; i < 200; ++i) w.one();
    assert(S(w.g.roamWeb(a, 2, 120000, w.seen, 1, w.t, w.d)) == "locked");
    assert(S(w.g.roamWeb(w.g.arm, 2, 120001, w.seen, 1, w.t, w.d)) == "invalid");
    assert(S(w.g.roamWeb(w.g.arm, 2, 120000, w.t - 400, 1, w.t, w.d)) == "stale");
    assert(S(w.g.roamWeb(w.g.arm, 2, 120000, w.seen, 1, w.t, w.d)) == "stale");
    assert(S(w.g.roamWeb(w.g.arm, 3, 120000, w.seen, 1, w.t, w.d)) == "accepted"); }
  { World w = moving();                          // no other command moves it or keeps it going
    assert(S(w.g.holdWeb(w.g.arm, 9, 1, w.t, w.d)) == "locked" && S(w.g.stepWeb(w.g.arm, 9, 1, 100, w.seen, w.t, w.d)) == "locked");
    assert(S(w.g.releaseWeb(w.g.arm, 9, w.t)) == "locked"); }
  { World w = track(3); for (int i = 0; i < 600; ++i) w.one();            // held by hand: still 0.3 s
    assert(S(w.g.holdWeb(w.g.arm, 1, 1, w.t, w.d)) == "accepted");
    w.silentFrom = w.t; w.silentTo = ~0u; const uint32_t last = w.seen;
    while (w.g.mode == WEB_BENCH) { w.one(); w.g.holdWeb(w.g.arm, 1, 1, w.t, w.d); }
    assert(w.t - last <= 306 && S(w.g.why) == "link_timeout"); }
  { World w = moving(); uint32_t n = 0, end = 0;                         // legs follow each other without gaps in number
    while (w.g.mode == ROAM && w.t < 60000) { w.one(); auto& l = w.g.roam.leg();
      if (l.number != n) { assert(l.number == n + 1 || !n); assert(l.start >= end); n = l.number; }
      if (l.end) { assert(l.end >= l.start && l.why); end = l.end; } }
    assert(n > 8); }
}

// Real wall geometry from the V22 simulator. Two valid range devices with
// no random dropouts, but rear beyond its physical range still fails closed.
// Demand measured nontrivial movement, no simulated impact, and no application
// of opposite power with significant residual speed. Report M1 separately.
static void boundedRooms() {
  for (int size : {2000, 2500}) {
    int full = 0, m1 = 0, reversals = 0, peak = 0, leg2 = 0, backs = 0;
    std::map<S, int> reasons;
    unsigned motor = 0;
    double travel = 0;
    for (int seed = 1; seed <= 100; ++seed) {
      World w;
      w.dice.seed(seed);
      w.bounded = true;
      w.car.box(0, 0, size, size);
      w.car.x = size * .35f; w.car.y = size * .5f;
      w.car.h = (w.r() - .5f) * .8f;
      assert(w.begin(120000, seed * 7919) == "accepted");
      int previous = 0, span = 0, longest = 0;
      while (w.g.mode == ROAM) {
        const float speed = w.car.v;
        w.one();
        span = w.car.v > 50 ? span + 3 : 0;
        longest = std::max(longest, span);
        if (w.g.moving) {
          const int way = bits[w.g.moving] & 1 ? 1 : -1;
          if (previous && previous != way) {
            assert(way * speed >= -50);
            ++reversals;
          }
          previous = way;
        }
      }
      assert(!w.g.moving && !w.car.hardest && !w.car.hardestBack);
      backs += w.g.roam.backs != 0;
      leg2 += longest >= 2000;
      const bool done = S(w.g.roamWhy) == "complete";
      ++reasons[w.g.roamWhy];
      full += done;
      m1 += done && w.on >= 60000;
      motor += w.on;
      travel += w.car.driven;
      peak = std::max(peak, int(w.on));
    }
    assert(backs >= 80 && reversals >= 100 && leg2 >= 50 && travel > 1e5);
    printf("bounded %d mm: reversed %d/100, %d changes, fwd >=2s incl coast %d, "
           "mean %.2f m motor %.2f s peak %.2f s complete %d/100 M1 %d/100\n",
           size, backs, reversals, leg2, travel / 1e5, motor / 1e5, peak / 1e3, full, m1);
    for (const auto& reason : reasons) printf("  %s=%d", reason.first.c_str(), reason.second);
    printf("\n");
  }
}
int main() {
  limits();
  boundedRooms();
  // Keep the V22 performance goal mandatory. Report the loss of availability
  // on invalid-sensor room traces. Run all 400 before asserting the result.

  bool oldMet = true;
  // Repeat all V22 rooms, including floor echoes and missing returns.
  // A missing range now denies the run. Preserve the impact and timing
  // checks, and measure sustained throughput separately with valid data.
  for (bool calibrated : {false, true})
  for (int kind = 0; kind < 4; ++kind) {
    int refused = 0, full = 0, bump = 0, bumpBack = 0; double onAll = 0, time = 0, far = 0; std::vector<int> ons; float worst = 0, worstBack = 0;
    std::string ends;
    const float gain = kind == 1 ? 450 : kind == 2 ? 1000 : 700;
    for (unsigned s = 1; s <= 100; ++s) {
      World w = calibrated ? track(s, gain) : room(s, gain, kind == 3);
      const S got = w.begin(120000, s * 7919);
      if (got != "accepted") {
        assert(!calibrated && got == "range_lost" && !w.g.moving && w.on == 0);
        ++refused;
        ons.push_back(0);
        continue;
      }
      const uint32_t t0 = w.t; w.on = 0;
      w.until(130000);
      assert(w.g.mode == LOCK && w.t - t0 <= 120010);
      const S why = w.g.roamWhy;
      full += why == "complete"; if (why != "complete") ends += why + " ";
      onAll += w.on; time += w.t - t0; far += w.car.driven; ons.push_back(w.on / 1000);
      bump += w.car.hardest > 60; bumpBack += w.car.hardestBack > 60;
      worst = std::max(worst, w.car.hardest); worstBack = std::max(worstBack, w.car.hardestBack);
    }
    std::sort(ons.begin(), ons.end());
    printf("%s denied=%d ", calibrated ? "valid synthetic track" : "V22 rooms", refused);
    assert(bump <= 8 && bumpBack <= 12);
    if (calibrated) assert(full >= 80 && ons[50] >= 55 && bump <= 8 && bumpBack <= 12);
    else oldMet &= full >= 80 && ons[50] >= 55 && bump <= 8 && bumpBack <= 12;
    printf("gain %.0f echoes %d: full 2 min %d/100, motor %.0f %%, median %d s, %.1f m each, hits ahead %d (max %.2f m/s) behind %d (max %.2f) | %s\n",
           gain, kind == 3, full, time ? 100 * onAll / time : 0, ons[50], far / 1e5, bump, worst / 1000, bumpBack, worstBack / 1000, ends.substr(0, 160).c_str());
  }
  printf("Original V22 room throughput goal: %s\n", oldMet ? "PASS" : "FAIL");
  fflush(stdout);
  return oldMet ? 0 : 1;
}
