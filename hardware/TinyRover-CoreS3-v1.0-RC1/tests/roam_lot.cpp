// The way by lot (Roam.h, `draw`), off unless asked for. In World::step every step is taken twice, with the lot and
// without: stopping, backing, turning round, the speed limit and the end of a run must be the same, only the wheels differ.
#define main rooms_main
#include "roam.cpp"
#undef main

int main() {
  // Off is the car as it was: nothing drawn, nothing told. Words that make no sense are off or the most allowed.
  for (int pick : {0, -5, 1000}) {
    World w = room(3); w.eyes = true;
    for (int i = 0; i < 600; ++i) w.one();
    assert(S(w.g.roamWeb(w.g.arm, w.run, 120000, w.seen, 7, w.t, w.d, pick)) == "accepted");
    assert(w.g.roam.pick == (pick > 0 ? Roam::pickMost : 0));
    while (w.g.mode == ROAM) { w.one(); for (auto& l : w.g.roam.log) assert(pick > 0 || !l.drawn); }
  }
  World::lot = Roam::pickMost;
  limits();                             // everything that ends a run or cuts the motors, once more
  printf("limits hold with the lot\n");
  // Rooms with chair legs, knocks felt. Without pictures nothing is drawn.
  for (bool eyes : {true, false}) for (float gain : {900.f, 1500.f}) for (int pick : {0, 25, 50}) {
    if (!eyes && pick != 50) continue;
    World::lot = pick; World::lots = 0; for (long& n : World::turnsLot) n = 0;
    int full = 0, knocks = 0, aheadOf = 0; double far = 0, secs = 0; float worst = 0, worstBack = 0;
    for (unsigned s = 1; s <= 60; ++s) {
      World w = room(s, gain, s % 3 == 0); w.eyes = eyes; w.knocking = w.feels = true; w.reach = s % 2 ? 600 : 2000; w.car.drag = 1;
      for (int i = 0; i < 6; ++i) {
        Car::Post p{300 + w.r() * 3500, 300 + w.r() * 3500};
        if (hypotf(p.x - w.car.x, p.y - w.car.y) > 400) w.car.posts.push_back(p);
      }
      assert(w.begin(120000, s * 7919) == "accepted"); const uint32_t t0 = w.t;
      w.until(130000); assert(w.g.mode == LOCK && w.t - t0 <= 120010);
      full += S(w.g.roamWhy) == "complete"; knocks += w.knocks; aheadOf += w.knocksAhead; far += w.car.driven; secs += (w.t - t0) / 1000.;
      worst = std::max(worst, w.car.hardest); worstBack = std::max(worstBack, w.car.hardestBack);
    }
    printf("camera %d gain %.0f lot %d: full %d/60, %.1f m each, knocks %d (ahead %d) max %.2f/%.2f, drawn %ld in %.0f min: straight %ld left %ld right %ld\n",
           eyes, gain, pick, full, far / 1e5, knocks, aheadOf, worst / 1000, worstBack / 1000, World::lots, secs / 60, World::turnsLot[0], World::turnsLot[1], World::turnsLot[2]);
    assert(eyes && pick ? World::lots > 50 : !World::lots);
    if (eyes) assert(full >= 44 && worst <= 850);       // as in roam.cpp; back it goes as without the lot
  }
}
