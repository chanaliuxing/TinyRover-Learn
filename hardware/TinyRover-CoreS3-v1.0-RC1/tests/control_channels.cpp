#include "../firmware/cores3/TinyRover/Gate.h"
#include <cassert>
#include <cstring>

int main() {
  Data data;
  for (int action=1; action<=8; ++action) {
    Gate g;
    g.beat(1000);
    auto arm = g.arm;
    // No camera events during a long manual hold.
    for (unsigned now=1000; now<31000; now+=50) {
      if (now%100 == 0) g.beat(now);
      g.holdWeb(arm, 1, action, now, data);
      g.tick(now+49, data);
      assert(g.moving==action && g.start==1000);
    }
    assert(!strcmp(g.releaseWeb(arm, 1, 31000),"released"));
    assert(!g.moving && g.duration==30000);
    g.beat(31000); g.beat(31200);
    g.holdWeb(arm, 2, action, 31200, data);
    assert(g.moving==action);
    // Live camera and HB, but no renewals.
    g.observe(1,31399,arm);
    g.beat(31399);
    g.tick(31400,data);
    assert(!g.moving && !strcmp(g.why,"hold_timeout"));
    g.beat(31600);
    g.holdWeb(arm,3,action,31600,data);
    assert(g.moving==action);
    // Camera + renewals cannot substitute for the independent heartbeat.
    for (unsigned t=31650;t<=31900;t+=50) {
      g.observe(t,t,arm);
      g.holdWeb(arm,3,action,t,data);
      g.tick(t,data);
    }
    assert(!g.moving && !g.linked);
    g.beat(31901);
    g.holdWeb(arm,3,action,31902,data);
    assert(!g.moving);
  }
}
