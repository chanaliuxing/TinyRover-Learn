// Explicit ToF-only board. Synthetic samples only. No I/O or motor outputs.
#define TINYROVER_GUIDE 1
#define TINYROVER_GUIDE_TOF1 1
#include "../firmware/cores3/TinyRover/LocalPad.h"
#include <cassert>
#include <string>

struct Trial {
  Gate g;
  LocalPad pad;
  Data d;
  uint32_t now;
  Trial(uint32_t t = 600, int mm = 1400) : now(t) {
    d.ok = true;
    d.frontStatus = 0;
    d.shake = .01f;
    d.az = 1;
    d.front.mm = mm;
    d.probeSonar(2, now-300);
    for (int dt = 300; dt >= 0; dt -= 50) sample(now-dt);
    g.observe(10, now-20, g.arm);
  }
  void sample(uint32_t t) {
    g.beat(t);
    d.front.at = d.imuAt = t;
    pad.sample(g, d, t, 0, 0, false);
  }
  std::string step(unsigned ms=150, unsigned ttl=150) {
    return g.guide(g.arm, 10, ms, ttl, now, d);
  }
};

int main() {
  assert(std::string(guideHello) == ",\"guide\":2,\"guide_hw\":\"tof1\"}\n");
  auto wire = [](const std::string& s) {
    return guideWire(s.data(), s.size(), 5, 3, 10, 0, 150, 150);
  };
  assert(wire("5 3 GUIDE 10 0 FTOF 150 150"));
  assert(!wire("5 3 GUIDE 10 0 F 150 150"));
  assert(!wire("5 3 GUIDE 10 0 FTOF 150 150 "));
  assert(!wire("5 3 GUIDE 10 0 FTOF 0150 150"));
  for (unsigned n : {0, 50, 149, 151, 180}) {
    assert(Trial().step(n) == "invalid");
    assert(Trial().step(150, n) == "invalid");
  }
  for (int mm : {1000, 2000}) {
    Trial ok(UINT32_MAX - 60, mm);
    assert(ok.step() == "accepted");
    ok.sample(ok.now+75);
    ok.sample(ok.now+149);
    assert(ok.g.mode == GUIDED && ok.g.moving == 1);
    ok.sample(ok.now+150);
    assert(ok.g.mode == LOCK && !ok.g.moving && ok.g.cool);
    assert(ok.g.guideDone.seq == 10 && !strcmp(ok.g.guideDone.result, "complete"));
    assert(ok.step() != "accepted");
  }
  Trial seen;
  seen.d.probeSonar(0, 500);
  seen.d.sonar = {1000, 300};
  assert(seen.step() == "accepted");
  seen.d.probeSonar(2, 601);
  seen.d.sonar = Distance();
  seen.sample(601);
  assert(seen.d.sonarSeen && !seen.g.moving && !strcmp(seen.g.guideDone.result,"sonar_unknown"));
  seen.g.reset(602);
  for (unsigned t=650; t<=1250; t+=50) seen.sample(t);
  seen.g.observe(11, 1250, seen.g.arm);
  assert(!strcmp(seen.g.guide(seen.g.arm,11,150,150,1250,seen.d),"sonar_unknown"));
  Trial failed;
  failed.d.probeSonar(0,500);
  failed.d.sonar={1200,450};
  failed.d.sonarFault=true;
  assert(failed.step()=="sonar_unknown");
  failed.d.sonar.mm=280;
  assert(!strcmp(failed.g.block(1,600,failed.d),"front_close"));
  Trial late;
  late.g.observe(10, 450, late.g.arm);
  assert(late.step()=="stale");
  Trial superseded;
  superseded.g.observe(11,590,superseded.g.arm);
  assert(superseded.step()=="stale");
  Trial shook;
  shook.d.front.mm += 9;
  assert(shook.step()=="unsettled");
  for (int i=0; i<20; ++i) {
    for (bool running : {false, true}) {
      Trial x;
      if (running) assert(x.step()=="accepted");
      auto& d = x.d;
      auto& g = x.g;
      switch (i) {
        case 0: d.front.mm=999; break;
        case 1: d.front.mm=2001; break;
        case 2: d.front.at-=100; break;
        case 3: d.frontStatus=1; break;
        case 4: d.probeSonar(4,600); break;
        case 5: d.sonarAbsent=false; break;
        case 6: d.sonarProbeAt=600u-2500; break;
        case 7: d.probeSonar(0,500); break;
        case 8: d.probeSonar(0,500); d.sonar={999,450}; break;
        case 9: d.probeSonar(0,500); d.sonar={1000,250}; break;
        case 10: d.probeSonar(0,500); d.sonar={4501,450}; break;
        case 11: d.sonar={800,450}; break;
        case 12: d.imuAt-=120; break;
        case 13: d.hit=true; break;
        case 14: d.tilt=true; break;
        case 15: g.hb-=300; break;
        case 16: g.guideLost(600); break;
        case 17: g.linkFault(600,"wifi_lost"); break;
        case 18: x.pad.sample(g,d,600,1,0,true); break;
        case 19: g.stop(600,"stop"); break;
      }
      if (!running) assert(x.step()!="accepted");
      g.tick(600,d);
      assert(!g.moving);
      if (running) assert(g.mode==LOCK);
    }
  }
}
