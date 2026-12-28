// Driving by itself, through the real Gate, in simulated rooms. No hardware, and no proof for the
// real car: only that the limits hold and that it keeps going.
#include "../firmware/cores3/TinyRover/LocalPad.h"
#include <algorithm>
#include <cassert>
#include <cstdio>
#include <random>
#include <string>
#include <vector>
using S = std::string;

struct Car {                      // straight walls and boxes, one thin beam each way
  struct Wall { float x1, y1, x2, y2; };
  std::vector<Wall> walls;
  float x = 0, y = 0, h = 0, v = 0, gain = 700, drag = 1.7f, dead = .4f, radius = 900, left = 1;      // left: how well it turns that way, on this car badly
  bool stuckNow = false; float drift = -1.7f, shift = 0, early = 0;      // the gyroscope's error: at rest, more while driving, more before the first leg
  struct Post { float x, y; };
  std::vector<Post> posts;              // chair legs: the camera sees them, the front range mostly not
  std::vector<Post> ghosts;             // the camera sees something there, and nothing is
  bool knocked = false;
  // Free floor along straight on (0) or a turn (1 left, -1 right), for a car 180 mm wide.
  float corridor(int side) const {
    float best = 3000;
    for (float s = 0; s < 3000; s += 25) {
      const float a = side ? side * s / radius : 0;
      const float fx = side ? radius * sinf(fabsf(a)) : s, fy = side ? side * radius * (1 - cosf(a)) : 0;
      const float px = x + cosf(h) * fx - sinf(h) * fy, py = y + sinf(h) * fx + cosf(h) * fy;
      for (auto& p : posts) if (hypotf(p.x - px, p.y - py) < 105) return s;
      for (auto& p : ghosts) if (hypotf(p.x - px, p.y - py) < 250) return s;
      if (s > 0) { Car c = *this; c.x = px; c.y = py; c.h = h + a; if (c.ray(c.h) < 30) return s; }
    }
    return best;
  }
  bool touches(float nx, float ny) const {
    for (auto& p : posts) if (hypotf(p.x - nx, p.y - ny) < 105 && hypotf(p.x - nx, p.y - ny) < hypotf(p.x - x, p.y - y)) return true;
    return false;
  }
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
    const bool leg = touches(x + cosf(h) * d, y + sinf(h) * d);
    if ((d > 0 && ray(h) < d + 5) || (d < 0 && ray(h + M_PI) < -d + 5) || leg) {
      if (fabsf(v) > 150) knocked = true;
      if (d > 0) hardest = std::max(hardest, v); else hardestBack = std::max(hardestBack, -v);
      v = 0;
      return;
    }
    x += cosf(h) * d; y += sinf(h) * d; driven += fabsf(d);
    h += side * d / radius * (side * d > 0 ? left : 1);
  }
};

struct World {
  Gate g; Data d; Car car; std::mt19937 dice{1};
  uint32_t t = 1200, seen = 1200, on = 0, silentFrom = 0, silentTo = 0;
  bool eyes = false; float reach = 3000; uint32_t hitUntil = 0; std::vector<std::pair<uint32_t, uint32_t>> looks;
  int knocks = 0, knocksAhead = 0;
  bool renew = true, echoes = false, freezeFront = false, freezeRear = false, rearError = false; int fixedFront = 0; float noise = 8;
  float jitter = 0;
  bool numb = false;                    // it answers, but always 0
  bool feels = false;                   // the accelerometer tells whether it rolls
  bool knocking = false;                // a knock is felt, as on the car
  uint32_t run = 1, starts = 0; int before = 0, flips = 0, shorts = 0; uint32_t flipped = 0;
  float r() { return std::uniform_real_distribution<float>(0, 1)(dice); }
  void sense() {
    d.ok = true; d.imuAt = t;
    if (t % 66 == 0 && !freezeFront) {
      const float f = car.ray(car.h);
      const int mm = int((fixedFront ? fixedFront : f) + (r() * 2 - 1) * noise);
      const bool ok = f < reach && r() > .03f;
      d.front = Distance(ok || fixedFront ? std::max(40, mm) : -1, t); d.frontStatus = ok || fixedFront ? 0 : 7;
    }
    if (t % 72 == 0 && rearError) { d.rear = Distance(-1, t); d.rearStatus = -1; }
    else if (t % 72 == 0 && !freezeRear) {
      const float b = car.ray(car.h + M_PI);
      const bool ok = b < 1200;
      const bool floor = echoes && !ok && r() < .85f;
      d.rear = Distance(ok ? std::max(30, int(b + (r() - .5f) * 16)) : floor ? 220 + int(r() * 110) : -1, t);
      d.rearStatus = ok || floor ? 11 : 6;
    }
  }
  void one() {
    sense();
    const bool silent = t >= silentFrom && t < silentTo;
    if (!silent && t % 90 == 0) { g.beat(t); seen = t; }
    if (!silent && renew && t % 252 == 0 && g.mode == ROAM) g.roamWeb(g.arm, run, 0, seen, 0, t, d);
    if (eyes && t % 99 == 0 && !silent) {                  // a picture, known 210 ms later
      auto dm = [&](int side) { return unsigned(std::min(3000.f, car.corridor(side) * (.8f + .4f * r()) ) / 100); };
      looks.push_back({t, dm(1) * 10000 + dm(0) * 100 + dm(-1)});
    }
    while (!looks.empty() && t - looks[0].first >= 210) {
      g.roamLook(g.arm, run, looks[0].second, looks[0].first, t);
      looks.erase(looks.begin());
    }
    g.tick(t, d);
    const float before_v = car.v, before_h = car.h;
    car.move(g.moving, .003f);
    d.gy = (car.h - before_h) / .003f * 57.3f + car.drift + (g.moving ? car.shift : 0) + (g.mode == ROAM && !g.roam.legNumber ? car.early : 0) + (r() - .5f) * 4;
    const float j = (fabsf(car.v) > 60 ? .25f : g.moving ? .03f : .005f) * (.8f + .4f * r());      // as Sensors.h smooths it
    jitter += (j * j - jitter) * .01f;
    d.shake = numb ? 0 : feels ? sqrtf(jitter) : -1;
    if (car.knocked) { car.knocked = false; if (t >= hitUntil) { ++knocks; knocksAhead += before_v > 0; } hitUntil = t + 1000; }
    if (knocking) d.hit = t < hitUntil;
    if (g.moving) on += 3;
    if (g.moving && !before) ++starts;
    if (!g.moving != !before) { if (!g.moving && t - flipped < 60) ++shorts; flipped = t; ++flips; }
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

static World moving(unsigned seed = 3) {
  World w = room(seed);
  assert(w.begin() == "accepted");
  while (!w.g.moving) w.one();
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
// V34: the camera sees something, the laser measures far beyond it. It backs a little, stands, and goes to see in small steps.
static void probing() {
  int tries = 0, passed = 0, felt = 0, cut = 0, fell = 0, wrong = 0, dead = 0; float hardest = 0, broken = 0;
  // nothing there; a leg; the link lost on the way; laid over on the way; a leg and an accelerometer that says 0 on the way; or always
  for (int kind = 0; kind < 6; ++kind) for (unsigned s = 1; s <= 120; ++s) {
    World w; w.dice.seed(s); w.eyes = w.feels = w.knocking = true; w.reach = 3000; w.car.gain = s % 2 ? 900 : 1500; w.car.drag = 1;
    w.car.box(0, 0, 4200, 2400); w.car.x = 900; w.car.y = 1200;
    w.numb = kind == 5;
    if (kind >= 4) { w.car.gain = 1500; w.car.dead = .2f; }      // from the review of V34: 1.34 m/s with an accelerometer that said 0
    (kind == 1 || kind >= 4 ? w.car.posts : w.car.ghosts).push_back({2100, 1200 + (w.r() - .5f) * 60});
    assert(w.begin(60000, s * 7919) == "accepted"); const uint32_t end = w.t + 62000;
    uint32_t leg = 0, on = 0; bool was = false;
    while (w.t < end && w.g.mode == ROAM) {
      const bool before = w.g.roam.probing; const float touched = w.car.hardest, v = w.car.v;
      w.one();
      const Roam& r = w.g.roam;
      if (r.probing && !before) { ++tries; dead += kind == 4; on = w.t; if (kind == 2) { w.silentFrom = w.t + 300; w.silentTo = w.t + 60000; } }
      if (r.probing) {
        was = true;
        assert(!w.g.moving || w.g.moving == 1);                 // straight on only
        assert(v < 650 && w.t - on <= Roam::probeMs + 50);
        if (kind == 4) w.numb = true;
        if (kind == 3 && w.t - on > 300) w.d.fallen = true;     // it lies over
      }
      if (before && w.car.hardest > touched) (kind == 4 ? broken : hardest) = std::max(kind == 4 ? broken : hardest, w.car.hardest);
      for (; leg < r.legNumber; ++leg) if (leg) { const auto& l = r.log[leg % Roam::legs]; passed += l.why == Roam::passed;
        const bool tried = leg > 1 && r.log[(leg - 1) % Roam::legs].why == Roam::doubted;
        wrong += (kind == 0 && tried && l.why == Roam::stood) || (kind == 1 && l.why == Roam::passed && fabsf(w.car.posts[0].y - w.car.y) < 105 && w.car.posts[0].x > w.car.x); }
      assert(kind != 5 || !r.probing);                          // one that never shows it rolling: no tries
    }
    assert(w.g.roam.probes <= Roam::probesMost && w.g.roam.probeHits <= Roam::probeHitsMost); felt += w.g.roam.probeHits;
    if (kind == 3 && w.d.fallen) { ++fell; assert(w.g.mode != ROAM && !w.g.moving && S(w.g.roamWhy) == "tilt"); }
    if (kind == 2 && was) { ++cut; assert(w.g.mode != ROAM && !w.g.moving && S(w.g.roamWhy) == "link_timeout"); }
  }
  printf("slow tries: %d (%d with a dead accelerometer), passed %d, felt something %d, links lost %d and laid over %d on the way, hardest touch %.2f m/s, %.2f with a dead accelerometer, wrong answers %d\n", tries, dead, passed, felt, cut, fell, hardest / 1000, broken / 1000, wrong);
  assert(tries >= 60 && passed >= 20 && felt >= 5 && cut >= 10 && fell >= 10 && hardest <= 300 && dead >= 20 && broken <= 600 && wrong * 20 <= tries);
}
static void limits() {
  { World w = moving(); const uint32_t t0 = w.t;                 // the link goes silent
    w.silentFrom = w.t; w.silentTo = w.t + 20000; const uint32_t last = w.seen;
    w.until(20000);
    assert(w.t - last >= 2700 && w.t - last <= 3006 && w.t - t0 <= 3006 && S(w.g.roamWhy) == "link_timeout"); }
  { World w = moving(); w.silentFrom = w.t; w.silentTo = w.t + 2500;   // a stall it rides out
    w.until(5000); assert(w.g.mode == ROAM); }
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
  { World w = moving(); w.d.fallen = true; w.one(); w.d.fallen = false; stays(w, "tilt"); }   // it lies over
  for (bool tilt : {false, true}) {              // a knock: off at once, off while it lasts, then away from it, 5 at most
    World w = moving(); int n = 0;
    while (w.g.mode == ROAM && w.t < 100000) {
      while (!w.g.moving && w.g.mode == ROAM) w.one();
      if (w.g.mode != ROAM) break;
      for (int i = 0; i < 200 && w.g.moving; ++i) w.one();
      if (!w.g.moving) continue;
      const int way = bits[w.g.moving] & 3;
      (tilt ? w.d.tilt : w.d.hit) = true; ++n;
      w.one(); assert(!w.g.moving);
      if (n == 5) break;
      for (int i = 0; i < 333; ++i) { w.one(); assert(!w.g.moving && w.g.mode == ROAM); }
      w.d.hit = w.d.tilt = false;
      while (!w.g.moving && w.g.mode == ROAM) w.one();
      assert(w.g.mode != ROAM || (bits[w.g.moving] & 3) != way);
    }
    // Tilted again before it was seen to back off what it climbed: that ends it at once.
    assert((n == 5 || (tilt && n >= 2)) && S(w.g.roamWhy) == "impact"); w.d.hit = w.d.tilt = false; stays(w, "impact"); }
  { World w = moving();                          // it climbs on something: off at once, and away from it, long before it lies over
    for (int i = 0; i < 200 && w.g.moving; ++i) w.one();
    while (!(bits[w.g.moving] & 1) && w.g.mode == ROAM) w.one();
    assert(w.g.mode == ROAM); w.d.lean = true; w.one(); assert(!w.g.moving);
    for (int i = 0; i < 333; ++i) { w.one(); assert(!w.g.moving && w.g.mode == ROAM); }
    w.d.lean = false; while (!w.g.moving && w.g.mode == ROAM) w.one();
    assert(w.g.mode == ROAM && bits[w.g.moving] & 2); }
  for (int later : {0, 60, 200, 500}) {          // it knocks first and climbs a moment later: never forward again
    for (unsigned seed = 1; seed <= 20; ++seed) {
      World w = moving(seed);
      for (int i = 0; i < 4000 && !(bits[w.g.moving] & 1 && w.g.roam.rolling) && w.g.mode == ROAM; ++i) w.one();
      if (w.g.mode != ROAM || !(bits[w.g.moving] & 1)) continue;
      w.d.hit = true; for (int i = 0; i < later / 3; ++i) w.one();
      w.d.lean = true; for (int i = 0; i < 334; ++i) { w.one(); assert(!w.g.moving); }
      w.d.hit = w.d.lean = false; while (!w.g.moving && w.g.mode == ROAM) w.one();
      assert(w.g.mode != ROAM || bits[w.g.moving] & 2); } }
  int ends = 0;                                  // the same with a wall behind: it backs off or ends, but never climbs twice
  for (float gap : {230.f, 260.f, 320.f, 380.f, 450.f, 2000.f}) for (float bar : {60.f, 120.f, 300.f}) for (unsigned seed = 1; seed <= 20; ++seed) {
    World w; w.dice.seed(seed); w.feels = true; w.eyes = seed % 2; w.car.gain = seed % 3 ? 900 : 1500; w.car.box(0, 0, 3600, 3000);
    w.car.x = gap; w.car.y = 1500; w.car.h = 0;
    if (S(w.begin(20000, seed)) != "accepted") continue;
    const float at = w.car.x + bar; uint32_t until = 0; bool on = false; float x = 0;
    while (w.g.mode == ROAM) {
      if (w.car.x > at && w.car.v > 0 && w.t >= until) { until = w.t + 1000; w.car.x = at - 1; w.car.v = 0; on = true; x = w.car.x; }
      w.d.lean = w.t < until; w.one();
      if (on && w.car.x < x - 60) on = false;
      assert(!(on && w.t > until && bits[w.g.moving] & 1)); }
    assert(w.car.hardestBack < 300);              // nor hard into the wall behind
    ends += S(w.g.roamWhy) == "no_room"; }
  assert(ends > 0);
  for (unsigned seed = 1; seed <= 20; ++seed) {  // it hangs on what it climbed, nothing in reach: pushing back is no moving back
    World w; w.dice.seed(seed); w.feels = true; w.car.gain = 900; w.car.box(0, 0, 6000, 3000); w.car.x = 2500; w.car.y = 1500; w.car.h = 0;
    assert(w.begin(120000, seed) == "accepted");
    while (w.g.mode == ROAM && !(bits[w.g.moving] & 1 && w.g.roam.rolling)) w.one();
    w.car.stuckNow = true; w.car.v = 0; w.d.lean = true; for (int i = 0; i < 334; ++i) w.one();
    w.d.lean = false; w.on = 0;
    while (w.g.mode == ROAM) { w.one(); assert(!(bits[w.g.moving] & 1)); }
    assert(w.on < 40000); }
  // Jolted and tipped each time it backs, the tipping up to 150 ms after the jolt: one more try, never a third.
  for (int late : {0, 60, 150}) for (bool wall : {false, true}) {
    int twice = 0;
    for (unsigned seed = 1; seed <= 40; ++seed) {
      World w; w.dice.seed(seed); w.feels = true; w.eyes = seed % 2; w.car.gain = seed % 3 ? 900 : 1500; w.car.box(0, 0, 4000, 3000);
      w.car.x = wall ? 260 : 2000; w.car.y = 1500; w.car.h = 0;
      if (S(w.begin(60000, seed)) != "accepted") continue;
      int jolts = 0; uint32_t at = 0; bool on = false;
      while (w.g.mode == ROAM) {
        if (!on && w.g.roam.phase == Roam::Back && w.g.roam.poweredMs >= 300) { on = true; at = w.t; ++jolts; w.car.v = 0; }
        if (on && w.t >= at + late + 1000) on = false;
        w.d.hit = on && w.t < at + 1000; w.d.lean = on && w.t >= at + late; w.one();
        if (on) assert(!w.g.moving);
        if (bits[w.g.moving] & 1 && w.g.roam.rolling) jolts = 0;
        assert(jolts <= 2);
        twice += jolts == 2 && !on && w.g.mode != ROAM; } }
    printf("jolted behind, tipping %d ms later, wall %d: pushed twice in %d of 40\n", late, wall, twice);
    assert(wall || twice >= 10); }
  // Climbed ahead first, then tipped while backing off it: over at once, however its wheels jitter.
  for (int late : {0, 60}) for (int pushed : {150, 300, 450}) for (unsigned seed = 1; seed <= 20; ++seed) {
    World w = moving(seed); w.feels = true;
    for (int i = 0; i < 4000 && !(bits[w.g.moving] & 1 && w.g.roam.rolling) && w.g.mode == ROAM; ++i) w.one();
    if (w.g.mode != ROAM || !(bits[w.g.moving] & 1)) continue;
    auto tip = [&] { for (int i = 0; i < 334; ++i) { w.d.hit = true; w.d.lean = i * 3 >= late; w.one(); } w.d.hit = false; w.d.lean = true; for (int i = 0; i < late / 3; ++i) w.one(); w.d.lean = false; };
    tip();
    while (w.g.mode == ROAM && !(w.g.roam.phase == Roam::Back && int(w.g.roam.poweredMs) >= pushed)) w.one();
    if (w.g.mode != ROAM || !w.g.roam.offAhead) continue;
    tip();
    while (w.g.mode == ROAM && !w.g.moving) w.one();
    assert(w.g.mode != ROAM || !(bits[w.g.moving] & 2)); }
  { World w; w.eyes = w.feels = w.knocking = true; w.car.gain = 900; w.car.box(0, 0, 3000, 700); w.car.x = 1000; w.car.y = 350;      // straight at a wall
    assert(w.begin() == "accepted"); float least = 9999;
    while (w.g.mode == ROAM && w.t < 60000 && w.g.roam.legNumber < 40) { w.one(); if (w.g.roam.phase == Roam::Forward) least = std::min(least, w.car.ray(w.car.h)); }
    printf("nearest to a wall: %.0f mm, knocks %d\n", least, w.knocks); assert(least < 150 && !w.knocks); }
  { World w = moving(); w.d.lean = true; w.until(5000); w.d.lean = false; stays(w, "impact"); }      // and hangs there
  for (int mm : {800, 2000}) {                   // held, and the accelerometer tells: it notices sooner than by the ranges
    int on[2];
    for (bool feels : {false, true}) {
      World w = room(3); w.feels = feels; w.car.stuckNow = true; w.fixedFront = mm; assert(w.begin() == "accepted"); w.on = 0;
      while (w.g.mode == ROAM) w.one();
      on[feels] = w.on; stays(w, "stuck"); }
    assert(on[1] < 40000 && on[1] <= on[0]); }
  { World w = moving(); w.d.hit = true; w.until(5000); w.d.hit = false; stays(w, "impact"); }    // it goes on and on: held in a hand
  { World w = moving(); const uint32_t t0 = w.t;                         // pictures add no time and start nothing
    w.renew = false; w.silentFrom = w.t; w.silentTo = ~0u;
    while (w.g.mode == ROAM) { w.one(); w.g.roamLook(w.g.arm, w.run, 303030, w.t - 100, w.t); }
    assert(w.t - t0 <= 3006 && S(w.g.roamWhy) == "link_timeout");
    assert(S(w.g.roamLook(w.g.arm, w.run, 303030, w.t - 100, w.t)) == "locked" && !w.g.moving); }
  { World w = moving(); auto& e = w.g.roam;                              // late, old, foreign or odd words are dropped
    assert(S(w.g.roamLook(w.g.arm, w.run, 302010, w.t - 100, w.t)) == "seen" && e.eye[0] == 3000 && e.eye[1] == 2000 && e.eye[2] == 1000);
    w.g.roamLook(w.g.arm, w.run, 101010, w.t - 200, w.t); assert(e.eye[1] == 2000);
    assert(S(w.g.roamLook(w.g.arm, w.run, 101010, w.t - 700, w.t)) == "stale" && S(w.g.roamLook(w.g.arm, w.run, 101010, w.t + 5, w.t)) == "stale");
    assert(S(w.g.roamLook(w.g.arm + 1, w.run, 101010, w.t, w.t)) == "locked" && S(w.g.roamLook(w.g.arm, w.run + 1, 101010, w.t, w.t)) == "locked");
    assert(S(w.g.roamLook(w.g.arm, w.run, 1000000, w.t, w.t)) == "invalid" && e.eye[1] == 2000); }
  { World w = moving(); for (int i = 0; i < 60; ++i) { w.t += 3; w.g.beat(w.t); w.g.tick(w.t, w.d); }
    stays(w, "imu_stale"); }
  { World w = moving(); w.freezeFront = true; const uint32_t t0 = w.d.front.at;     // the front stops answering
    while (w.g.moving) w.one();
    assert(w.t - t0 <= 230); w.until(5000); assert(w.t - t0 <= 1800); w.freezeFront = false; stays(w, "range_lost"); }
  { World w = room(3); assert(w.begin(8000) == "accepted"); const uint32_t t0 = w.t; w.until(20000);
    assert(w.t - t0 >= 8000 && w.t - t0 <= 8006); stays(w, "complete"); }
  for (bool error : {false, true}) {            // the rear stops answering, or answers with an error
    World w = moving(); w.freezeRear = !error; w.rearError = error; const uint32_t t0 = w.t;
    while (w.g.moving) w.one();
    assert(w.t - t0 <= 230);
    while (w.g.mode == ROAM) { w.one(); assert(!w.g.moving); }
    assert(w.t - t0 <= 1800); w.freezeRear = w.rearError = false; stays(w, "range_lost"); }
  { World w = room(3); for (int i = 0; i < 600; ++i) w.one();            // not during a knock or a tilt
    w.d.hit = true; assert(S(w.g.roamWeb(w.g.arm, 1, 120000, w.seen, 1, w.t, w.d)) == "impact"); w.d.hit = false;
    w.d.tilt = true; assert(S(w.g.roamWeb(w.g.arm, 2, 120000, w.seen, 1, w.t, w.d)) == "tilt"); }
  { World w = moving(); const uint32_t s = w.g.roamSeen;                 // only this run is kept going
    assert(S(w.g.roamWeb(w.g.arm + 1, w.run, 120000, w.seen, 1, w.t, w.d)) == "busy");
    assert(S(w.g.roamWeb(w.g.arm, w.run + 1, 120000, w.seen, 1, w.t, w.d)) == "busy");
    w.g.roamWeb(w.g.arm, w.run, 120000, s - 500, 1, w.t, w.d); assert(w.g.roamSeen == s); }
  { World w; w.car.box(0, 0, 3000, 3000);        // a real wall comes up behind while the front shows no movement
    w.car.x = 700; w.car.y = 1500; w.fixedFront = 700; assert(w.begin() == "accepted");
    while (w.g.moving != 2 && w.g.mode == ROAM) w.one();
    assert(w.g.moving == 2);
    const float from = w.car.x;
    while (w.g.moving == 2) w.one();
    w.g.stop(w.t, "stop");
    for (int i = 0; i < 300; ++i) w.one();
    assert(w.car.x < from - 5 && w.car.hardestBack == 0); }
  for (float noise : {8.f, 35.f, 50.f}) for (int mm : {0, 800, 2000}) {      // stands against something it cannot see: backs, then gives up
    World w = room(3); w.noise = noise; w.car.stuckNow = true; w.fixedFront = mm; assert(w.begin() == "accepted");
    bool backed = false;
    while (w.g.mode == ROAM) { w.one(); backed |= w.g.moving == 2; }
    assert(backed && w.on < 40000);
    stays(w, "stuck"); }
  for (float drift : {-6.f, 3.f, 6.f}) for (int mm : {0, 800, 2000}) {      // held, and the gyroscope drifts: that is no turn
    World w = room(3); w.car.drift = drift; w.car.stuckNow = true; w.fixedFront = mm; assert(w.begin() == "accepted");
    while (w.g.mode == ROAM) w.one();
    assert(w.on < 40000);
    stays(w, "stuck"); }
  for (float shift : {1.f, 2.f, 4.f}) for (float early : {0.f, 6.f, 10.f, 40.f}) for (int mm : {0, 800, 2000}) {      // or its zero was wrong
    World w = room(3); w.car.shift = shift; w.car.early = early; w.car.stuckNow = true; w.fixedFront = mm; assert(w.begin() == "accepted");
    while (w.g.mode == ROAM) w.one();
    assert(w.on < 40000);
    stays(w, "stuck"); }
  { World w = room(3); w.begin(); const uint32_t a = w.g.arm;            // refusals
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
  { World w = room(3); for (int i = 0; i < 600; ++i) w.one();            // held by hand: still 0.3 s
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

// A step across the room, unseen by laser and camera: it gets over only at `needs` mm/s, else it jolts, tips and stops.
static void ramps() {
  for (float needs : {450.f, 99999.f}) for (float gain : {900.f, 1200.f, 1500.f}) for (float dead : {.2f, .4f}) for (float learnt : {.0015f, .0006f}) {
    int ups = 0, over = 0, knocks = 0; float top = 0, hard = 0, back = 0;
    for (unsigned s = 1; s <= 60; ++s) {
      World w; w.dice.seed(s); w.eyes = w.feels = true; w.reach = s % 2 ? 600 : 2000; w.car.gain = gain; w.car.drag = 1; w.car.dead = dead;
      w.car.box(0, 0, 6000, 2600); w.car.x = 1300 + 500 * w.r(); w.car.y = 1300; w.car.h = (w.r() - .5f) * .3f;
      const float at = 2700; const int late = s % 3 * 60; assert(w.begin(120000, s * 7919) == "accepted"); uint32_t hit = 0; bool up = false, failed = false; float from = 0;
      w.g.roam.gain = learnt;                                         // a weak push near a wall may have taught it too little
      while (w.g.mode == ROAM) {
        const float x0 = w.car.x, v = w.car.v; w.one();
        const bool on = w.g.roam.runUp();
        if (on && !up) { ++ups; assert(!failed); }                    // it did not get over: no second run-up
        if (on) top = std::max(top, w.car.v);
        if (w.g.roam.phase == Roam::Forward) from = w.car.x; else back = std::max(back, from - w.car.x);
        if ((x0 < at) != (w.car.x < at)) {
          if (fabsf(v) >= needs) over += on && v > 0;
          else { failed |= on && v > 0; w.car.x = x0; w.car.v = 0; hard = std::max(hard, fabsf(v)); if (!hit || w.t - hit >= 1000 + late) { hit = w.t; ++knocks; } }
        }
        up = on;
        w.d.hit = hit && w.t - hit < 1000; w.d.lean = hit && w.t - hit >= late && w.t - hit < 1000 + late;
        if (w.d.hit) assert(!w.g.moving || w.t - hit < 6);
      }
    }
    printf("ramp needing %.0f mm/s, gain %.0f dead %.1f learnt %.4f: %d run-ups, back at most %.2f m, over in %d, fastest %.2f m/s, knocks %d, hardest %.2f\n", needs, gain, dead, learnt, ups, back / 1000, over, top / 1000, knocks, hard / 1000);
    assert((learnt < .001f || ups >= 10) && top <= 1100 && knocks <= 300 && (needs > 1000 || gain < 1200 || dead > .3f || learnt < .001f || over * 10 >= ups * 8));
  }
  // Something in the picture, or a laser reading: no run-up at all, whatever it felt.
  for (int kind = 0; kind < 2; ++kind) for (unsigned s = 1; s <= 40; ++s) {
    World w; w.dice.seed(s); w.feels = true; w.eyes = kind; w.reach = 3000; w.car.gain = 900; w.car.box(0, 0, 3000, 2600);
    w.car.x = 1500; w.car.y = 1300; w.car.h = (w.r() - .5f) * .3f; if (kind) { w.car.x = 2000; }      // the wall is 1 m ahead; or no pictures
    assert(w.begin(60000, s * 7919) == "accepted"); uint32_t hit = 0;
    while (w.g.mode == ROAM) {
      w.one();
      if (!hit && w.g.roam.phase == Roam::Forward && w.g.roam.rolling && w.car.v > 100 && (!kind || w.car.ray(w.car.h) < 900)) hit = w.t;
      w.d.hit = w.d.lean = hit && w.t - hit < 1000;
      if (hit && w.t - hit < 6000) assert(!w.g.roam.runUp());
    }
  }
}

int main() {
  limits();
  probing();
  ramps();
  // Rooms, batteries and floors.
  for (int kind = 0; kind < 4; ++kind) {
    int full = 0, bump = 0, bumpBack = 0; double onAll = 0, time = 0, far = 0; std::vector<int> ons; float worst = 0, worstBack = 0;
    std::string ends;
    const float gain = kind == 1 ? 450 : kind == 2 ? 1000 : 700;
    for (unsigned s = 1; s <= 100; ++s) {
      World w = room(s, gain, kind == 3);
      const S got = w.begin(120000, s * 7919);
      if (got != "accepted") { printf("refused %s\n", got.c_str()); assert(false); }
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
    assert(full >= 80 && ons[50] >= 55 && bump <= 8 && bumpBack <= 12);
    printf("gain %.0f echoes %d: full 2 min %d/100, motor %.0f %%, median %d s, %.1f m each, hits ahead %d (max %.2f m/s) behind %d (max %.2f) | %s\n",
           gain, kind == 3, full, 100 * onAll / time, ons[50], far / 1e5, bump, worst / 1000, bumpBack, worstBack / 1000, ends.substr(0, 160).c_str());
  }
  // As on the car that day: a full battery, the front blind beyond 0.6 or 2 m, chair legs, knocks felt.
  for (bool eyes : {false, true}) for (float gain : {900.f, 1500.f}) {
    int full = 0, knocks = 0, aheadOf = 0; std::vector<int> ons; double far = 0; std::string ends; float worst = 0, worstBack = 0; int flips = 0, shorts = 0; double secs = 0;
    for (unsigned s = 1; s <= 100; ++s) {
      World w = room(s, gain, s % 3 == 0); w.eyes = eyes; w.knocking = w.feels = true; w.reach = s % 2 ? 600 : 2000; w.car.drag = 1;
      for (int i = 0; i < 6; ++i) {
        Car::Post p{300 + w.r() * 3500, 300 + w.r() * 3500};
        if (hypotf(p.x - w.car.x, p.y - w.car.y) > 400) w.car.posts.push_back(p);
      }
      assert(w.begin(120000, s * 7919) == "accepted"); w.on = 0; const uint32_t t0 = w.t;
      w.until(130000); assert(w.g.mode == LOCK && w.t - t0 <= 120010);
      const S why = w.g.roamWhy; full += why == "complete"; if (why != "complete") ends += why + " ";
      ons.push_back(w.on / 1000); knocks += w.knocks; aheadOf += w.knocksAhead; far += w.car.driven;
      worst = std::max(worst, w.car.hardest); worstBack = std::max(worstBack, w.car.hardestBack);
      flips += w.flips; shorts += w.shorts; secs += (w.t - t0) / 1000.;
    }
    printf("%.0f switches a minute, %d presses under 60 ms of %d\n", flips / secs * 60, shorts, flips / 2);
    std::sort(ons.begin(), ons.end());
    printf("legs, camera %d gain %.0f: full %d/100, motor median %d s, >=60 s %d, %.1f m each, knocks %d (ahead %d) max %.2f/%.2f | %s\n", eyes, gain, full, ons[50],
           int(ons.end() - std::lower_bound(ons.begin(), ons.end(), 60)), far / 1e5, knocks, aheadOf, worst / 1000, worstBack / 1000, ends.substr(0, 130).c_str());
    if (!eyes) continue;
    // Since V27 it goes on to about 5 cm with pictures and keeps the old distances without them, so it knocks more
    // than the blind one: the owner asked for it on 2026-12-26. Looser than for V26, see docs/Driving-Loop.md.
    // 40 and 1150 until V27. On 2026-12-27 the owner accepted 65 and 1250: pushes now last long enough to move it.
    assert(full >= 72 && aheadOf <= 65 && worst <= 850 && worstBack <= 1250);
  }
  // From the review of V28. An accelerometer that says 0 all the time must not make a rolling car count as standing,
  // and backing that did move, with nothing ahead to measure, must not count as held.
  for (bool numb : {true, false}) {
    int zeroed = 0, wrong = 0, back = 0;
    for (unsigned s = 1; s <= 60; ++s) {
      World w = room(s, numb ? 1500 : 900); w.eyes = w.knocking = w.feels = true; w.numb = numb; w.reach = numb ? 2000 : 600; w.car.drag = .4f;
      for (int i = 0; i < 6; ++i) {
        Car::Post p{300 + w.r() * 3500, 300 + w.r() * 3500};
        if (hypotf(p.x - w.car.x, p.y - w.car.y) > 400) w.car.posts.push_back(p);
      }
      assert(w.begin(120000, s * 7919) == "accepted");
      float went = 0; int was = 0;
      while (w.g.mode == ROAM) {
        const int stuck = w.g.roam.stuck; const float v = w.g.roam.v;
        w.one();
        auto& q = w.g.roam;
        zeroed += was == Roam::Forward && q.phase == Roam::Forward && v > .05f && q.v == 0 && w.car.v > 150;
        if (was == Roam::Back) went -= std::min(0.f, w.car.v) * .003f;
        if (was == Roam::Back && q.phase == Roam::Rest) { ++back; wrong += q.stuck > stuck && went > 100; }
        if (q.phase != Roam::Back) went = 0;
        was = q.phase;
      }
    }
    printf("review, numb %d: %d times standing while it rolled, backed %d times, %d called held though it moved\n", numb, zeroed, back, wrong);
    assert(numb ? !zeroed : back > 100 && !wrong);
  }
  // Dead ends, as where it gave up on 2026-12-26: it must turn round and drive out, not only see it.
  for (int kind = 0; kind < 3; ++kind) {
    int got = 0, knocks = 0; std::vector<int> took; std::string ends;
    for (unsigned s = 1; s <= 100; ++s) {
      World w; w.dice.seed(s); w.eyes = true; w.knocking = true; w.reach = s % 2 ? 600 : 2000; w.echoes = s % 3 == 0;
      w.car.gain = s % 4 < 2 ? 900 : 1500; w.car.drag = 1; w.car.radius = 1200;
      w.car.left = s % 8 < 4 ? 1 : .2f;
      w.car.box(0, 0, 4000, 4000);
      const float half = kind == 2 ? 450 : 350 + 250 * w.r();
      if (kind == 0) {                  // nose in a pocket, open behind
        w.car.walls.push_back({0, 2000 - half, 900, 2000 - half}); w.car.walls.push_back({0, 2000 + half, 900, 2000 + half});
        w.car.x = 500 + 200 * w.r(); w.car.y = 2000; w.car.h = M_PI + (w.r() - .5f) * .4f;
      } else if (kind == 1) {           // a corner of the room
        w.car.x = w.car.y = 450 + 200 * w.r(); w.car.h = M_PI * (1 + .5f * w.r());
      } else {                          // among the legs of a chair, 2 in front of it
        w.car.x = 2000; w.car.y = 2000; w.car.h = 6.28f * w.r();
        const float c = cosf(w.car.h), n = sinf(w.car.h);
        for (float a : {-1.f, 1.f}) { w.car.posts.push_back({2000 + 420 * c - a * 200 * n, 2000 + 420 * n + a * 200 * c});
                                      w.car.posts.push_back({2000 - 500 * c - a * 220 * n, 2000 - 500 * n + a * 220 * c}); }
      }
      const float x0 = w.car.x, y0 = w.car.y;
      assert(w.begin(120000, s * 7919) == "accepted"); const uint32_t t0 = w.t; bool gone = false;
      while (w.g.mode == ROAM && !gone) { w.one(); gone = hypotf(w.car.x - x0, w.car.y - y0) > 1500; }
      got += gone; if (gone) took.push_back((w.t - t0) / 1000); else ends += S(w.g.roamWhy) + "@" + std::to_string((w.t - t0) / 1000) + " "; knocks += w.knocks;
    }
    std::sort(took.begin(), took.end());
    printf("%s: out %d/100, median %d s, knocks %d | %s\n", kind == 0 ? "pocket" : kind == 1 ? "corner" : "chair", got, took.empty() ? -1 : took[took.size() / 2], knocks, ends.substr(0, 150).c_str());
    assert(got >= 45);                  // V24 got 1, 6 and 100 out, V26 62, 58 and 100
  }
}
