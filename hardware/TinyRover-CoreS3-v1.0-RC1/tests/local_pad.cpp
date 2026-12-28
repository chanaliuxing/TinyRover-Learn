#include "../firmware/cores3/TinyRover/LocalPad.h"
#include <cassert>
int main() {
  Data data;
  for (int a = 1; a <= 8; ++a) {
    Gate g;
    LocalPad pad;
    // Interleave telemetry heartbeats, display work and independent cutoff.
    for (unsigned t = 1000; t < 31000; ++t) {
      if (t % 100 == 0) g.beat(t);
      if (t % 20 == 0) pad.sample(g, data, t, 1, a, t == 1000);
      if (t % 200 == 0) assert(pad.deferRefresh(1, g.moving));
      g.tick(t, data);
      assert(g.mode == LOCAL && g.moving == a && g.start == 1000);
    }
    pad.sample(g, data, 31000, 0, -1, false);
    assert(!g.touches);
    { Gate h; LocalPad p; h.beat(1); p.sample(h, data, 2, 1, 0, true); assert(h.touches == 1 && h.mode == LOCK); }
    assert(!g.moving && g.duration == 30000);
    assert(!pad.deferRefresh(0, false));
    pad.sample(g, data, 32000, 1, a, true);
    g.tick(32120, data);
    assert(!g.moving && !strcmp(g.why,"touch_timeout"));
    pad.sample(g, data, 32300, 1, a, false);
    assert(!g.moving);
    pad.sample(g, data, 32400, 0, -1, false);
    pad.sample(g, data, 32500, 1, a, true);
    assert(g.moving == a);
    pad.sample(g, data, 32510, 1, 0, false);
    assert(!g.moving);
    pad.sample(g, data, 33000, 1, a, true);
    assert(g.moving == a);
    pad.sample(g, data, 33010, 2, -1, false);
    assert(!g.moving);
  }
}
