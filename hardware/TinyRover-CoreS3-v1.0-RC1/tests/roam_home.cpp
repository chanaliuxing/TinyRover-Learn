// A furnished living room with a kitchen behind a door sill: how much of the floor does it reach?
// The camera is as on the real car on 2026-12-26: it calls things nearer than they are (about 0.7 of
// the laser, 0.45 to 1.05). Simulated, so no proof for the real car.
#define main rooms_main
#include "roam.cpp"
#undef main
#include <set>
#include <map>
#include <array>

struct Home : World {
  struct Patch { float x1, y1, x2, y2; };
  std::vector<Patch> mats, sills;       // a mat holds it back, a sill shakes it as it rolls over
  std::set<int> cells;
  int crossed = 0; uint32_t shakeUntil = 0; bool onSill = false; float bias = .72f; static inline bool anchored = false, edged = false;
  bool atEdge = false, tried = false; static inline float late = 150; uint32_t leanFrom = 0, leanUntil = 0, backAt = 0, joltAt = 0; int edges = 0; static inline float passes = .5f;
  uint32_t pressMs = 0; int presses = 0, ticks = 0;
  static bool in(const std::vector<Patch>& p, float x, float y) {
    for (auto& q : p) if (x > q.x1 && x < q.x2 && y > q.y1 && y < q.y2) return true;
    return false;
  }
  void chair(float x, float y, float s = 200) { for (float a : {-s, s}) for (float b : {-s, s}) car.posts.push_back({x + a, y + b}); }
  Home(unsigned seed) {
    dice.seed(seed); eyes = false; knocking = feels = true; echoes = seed % 3 == 0; reach = seed % 2 ? 1200 : 2000;
    car.gain = seed % 4 < 2 ? 900 : 1500; car.drag = .4f; car.radius = 1100;
    car.box(0, 0, 5200, 4000);
    car.walls.push_back({3600, 0, 3600, 1500}); car.walls.push_back({3600, 2500, 3600, 4000});      // the kitchen door, 1 m wide
    car.box(0, 3200, 2000, 4000);                                       // a sofa
    chair(1500, 1500, 450); chair(1500, 700); chair(2300, 1500);        // a table and two chairs
    chair(4600, 700);
    sills.push_back({3570, 1500, 3630, 2500});
    mats.push_back({2500, 2500, 3300, 3500});
    do { car.x = 300 + 4500 * r(); car.y = 300 + 3400 * r(); car.h = 6.28f * r(); } while (!roomy());
  }
  bool roomy() const {
    if (car.x < 2300 && car.y > 2900) return false;
    for (auto& p : car.posts) if (hypotf(p.x - car.x, p.y - car.y) < 300) return false;
    return car.ray(car.h) > 400 && car.ray(car.h + M_PI) > 250;
  }
  void tick() {
    if (t % 99 == 0 && g.mode == ROAM) {
      const float off = std::min(1.05f, std::max(.45f, bias + .17f * std::normal_distribution<float>(0, 1)(dice)));
      // roam_eyes.py, anchor(): the laser of the same moment stretches the picture; near things stay.
      const float wall = car.ray(car.h), beam = wall * std::min(1.1f, off + .1f);
      const float more = anchored && wall > 200 && wall < reach ? std::min(1.5f, std::max(1.f, wall / beam)) - 1 : 0;
      auto dm = [&](int side) { const float c = car.corridor(side), e = c * off;
        const float s = e * (1 + more * std::min(1.f, std::max(0.f, (e - 300) / 200)));
        return unsigned(std::min(3000.f, c >= 2900 && r() < .5f ? 3000 : s) / 100); };
      looks.push_back({t, dm(1) * 10000 + dm(0) * 100 + dm(-1)});
    }
    const bool sill = in(sills, car.x, car.y);
    if (sill && !onSill && fabsf(car.v) > 150) { shakeUntil = t + 250; ++crossed; }
    onSill = sill;
    if (in(mats, car.x, car.y)) car.v -= car.v * 1.5f * .003f;
    one();
    // Seen on 2026-12-27 at mat edges: 0.2 to 0.56 s after it began to push back it stopped, jolted and tipped.
    // How often a second push gets over is a guess: `passes`.
    if (edged && g.mode == ROAM && g.roam.phase == Roam::Back) {
      if (g.roam.phaseAt != backAt) { backAt = g.roam.phaseAt; atEdge = tried ? r() >= passes : r() < .25f; if (!atEdge) tried = false; joltAt = 200 + 360 * r(); }
      if (atEdge && g.roam.poweredMs >= joltAt) { atEdge = false; tried = true; ++edges; car.v = 0; car.knocked = true; leanFrom = t + uint32_t(late * r()); leanUntil = leanFrom + 1000; }
    }
    d.lean = t >= leanFrom && t < leanUntil;
    if (!g.moving) car.v -= std::max(-1.1f, std::min(1.1f, car.v));      // let go, the real one stands within a second
    if (g.moving && g.roam.phase == Roam::Forward) pressMs += 3;
    else if (pressMs) { ++presses; ticks += pressMs < 200; pressMs = 0; }
    d.hit = t < hitUntil || t < shakeUntil;
    cells.insert(int(car.x / 250) * 100 + int(car.y / 250));
  }
};

int homes() {
  int presses = 0, ticks = 0, cells = 0, knocks = 0, ahead = 0, full = 0, kitchens = 0; double far = 0, motor = 0; float worst = 0, worstBack = 0; std::string ends;
  double secs = 0; long legs = 0; std::vector<int> nears; std::map<int, std::vector<std::array<float, 3>>> ended; std::vector<int> reached;
  const int n = 200;
  for (int s = 1; s <= n; ++s) {
    Home w(s);
    const bool left = w.car.x < 3600;
    for (int i = 0; i < 600; ++i) w.tick();
    const S got = w.g.roamWeb(w.g.arm, w.run, 120000, w.seen, s * 7919, w.t, w.d);
    if (got != "accepted") { printf("refused %s\n", got.c_str()); return 1; }
    const uint32_t began = w.t; uint32_t seenLeg = 0; float least = 9999; w.cells.clear(); w.on = 0; bool other = false;
    while (w.g.mode == ROAM) { w.tick(); { auto& l = w.g.roam; if (l.phase == Roam::Forward) least = std::min(least, w.car.ray(w.car.h)); else if (l.phase == Roam::Back) { if (l.legNumber != seenLeg) { nears.push_back(least); auto& q = l.log[(l.legNumber - 1) % Roam::legs]; auto& a = ended[q.why]; a.push_back({w.car.ray(w.car.h), w.car.corridor(q.steer == 1 ? 1 : q.steer == 2 ? -1 : 0), l.tight ? 1.f : 0.f}); } seenLeg = l.legNumber; least = 9999; } } other |= (w.car.x < 3500) != left && (w.car.x < 3500 || w.car.x > 3700); }
    const S why = w.g.roamWhy; secs += (w.t - began) / 1000.;
    presses += w.presses; ticks += w.ticks;
    full += why == "complete"; if (why != "complete") ends += why + " ";
    cells += w.cells.size(); reached.push_back(w.cells.size()); knocks += w.knocks; ahead += w.knocksAhead; kitchens += other;
    far += w.car.driven; motor += w.on / 1000.; legs += w.g.roam.legNumber;
    worst = std::max(worst, w.car.hardest); worstBack = std::max(worstBack, w.car.hardestBack);
  }
  const char* W[] = {"none", "near", "stood", "steered", "moved", "rearNear", "floorUsed", "lost", "halted", "bumped", "seenAhead", "doubted", "passed"};
  for (auto& [k, v] : ended) { std::vector<float> a, b; int t = 0; for (auto& q : v) { a.push_back(q[0]); b.push_back(q[1]); t += q[2] > 0; } std::sort(a.begin(), a.end()); std::sort(b.begin(), b.end());
    printf("  forward ended %s %zu (tight %d): wall ahead median %.0f, free way median %.0f p90 %.0f\n", W[k], v.size(), t, a[a.size() / 2], b[b.size() / 2], b[b.size() * 9 / 10]); }
  std::sort(nears.begin(), nears.end()); printf("nearest wall before backing, mm: p10 %d median %d p90 %d (%zu)\n", nears[nears.size()/10], nears[nears.size()/2], nears[nears.size()*9/10], nears.size());
  std::sort(reached.begin(), reached.end());
  printf("forward presses %.0f a run, under 0.2 s %.0f %%\n", double(presses) / n, 100. * ticks / presses);
  printf("%s home: %.1f cells each (median %d), %.1f m, motor %.0f s, legs %.0f, through the door %d/%d, full %d, knocks %d (ahead %d) max %.2f/%.2f m/s | %s\n",
         Home::anchored ? "laser-anchored" : "camera alone", double(cells) / n, reached[n / 2], far / 1000 / n, motor / n, double(legs) / n, kitchens, n, full, knocks, ahead, worst / 1000, worstBack / 1000, ends.substr(0, 160).c_str());
  // Measured anew on 2026-12-27, when this car began to stop like the real one (it slid too far before; the old
  // limits were 26 cells, 110 full, 30 ahead). V27 in these rooms: 20.2 and 20.3 cells, 78 and 82 full, 26 and 42 ahead.
  if (Home::edged) { printf("with mat edges behind, a second push gets over %.1f: %.1f s a run\n", Home::passes, secs / n); return int(secs / n); }
  assert(cells >= 22 * n && full >= 100 && ahead <= 55);
  return cells;
}

int main() {
  const int before = homes();
  Home::anchored = true;
  const int with = homes();
  Home::edged = true;
  int last = 0;
  for (float p : {0.f, .5f, 1.f}) { Home::passes = p; const int s = homes(); assert(s >= last); last = s; }
  assert(last >= 40);                          // 23 s when one jolt behind ended it
  assert(with * 20 >= before * 19);         // it stops nearer to walls; it does not reach more of the floor
}
