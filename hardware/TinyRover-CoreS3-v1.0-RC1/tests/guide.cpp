// Synthetic only. This compilation unit cannot enable the firmware capability.
#define TINYROVER_GUIDE 1
#include "../firmware/cores3/TinyRover/GuideWire.h"
#include "../firmware/cores3/TinyRover/LocalPad.h"
#include <cassert>
#include <limits>
#include <string>

struct Trial {
  Gate g;
  LocalPad pad;
  Data d;
  uint32_t now;
  Trial(uint32_t t = 600) : now(t) {
    d.ok = true;
    d.frontStatus = 0;
    d.shake = .01f;
    d.az = 1;
    for (int dt = 300; dt >= 0; dt -= 50) sample(now-dt);
    g.observe(10, now-20, g.arm);
  }
  void sample(uint32_t t) {
    g.beat(t);
    d.front = {800, t};
    d.sonar = {800, t-150};
    d.imuAt = t;
    pad.sample(g, d, t, 0, 0, false);
  }
  std::string step(unsigned ms=180, unsigned ttl=180) {
    return g.guide(g.arm, 10, ms, ttl, now, d);
  }
};

static void wire() {
  auto exact = [](const std::string& s) {
    return guideWire(s.data(), s.size(), 5, 3, 10, 0, 150, 180);
  };
  const std::string cmd = "5 3 GUIDE 10 0 F 150 180";
  assert(std::string(guideHello) == ",\"guide\":1}\n");
  assert(!exact("5 3 GUIDE 10 0 FTOF 150 180"));
  assert(exact(cmd));
  assert(!exact(cmd + char(0)) && !exact(cmd + " ") && !exact(cmd + "\n"));
  assert(!exact("5 3 GUIDE 10 0 FR 150 180") && !exact("5 3 GUIDE 10 0 B 150 180"));
  assert(!exact("5 3 GUIDE 10 0 F +150 180") && !exact("5 3 GUIDE 10 0 F 4294967446 180"));
  assert(!exact("5 3 GUIDE10 0 F 150 180") && !exact("5 3 GUIDE 10 0 F 0150 180"));
  assert(!exact("5 3 GUIDE 10 0 F 150 -1") && !exact("5 3 GUIDE 10 0 F 150 180 stop"));
}

static void cutoff(uint32_t now) {
  Trial x(now);
  auto& g = x.g;
  const auto arm = g.arm;
  assert(x.step()=="accepted");
  assert(g.mode == GUIDED && !strcmp(names[g.mode],"GUIDED") && g.moving == 1);
  assert(g.start == now && g.frame == 10 && g.duration == 180 && g.number == 1);
  assert(x.step()=="locked" && !g.stepping);
  assert(!strcmp(g.stepWeb(arm,1,1,250,now,now,x.d),"locked"));
  assert(!strcmp(g.holdWeb(arm,1,1,now,x.d),"locked"));
  assert(!strcmp(g.fireRemote(arm,10,1,180,180,now,x.d),"locked"));
  assert(!strcmp(g.roamWeb(arm,1,5000,now,1,now,x.d),"locked"));
  for (int dt : {75,150,179}) {
    x.sample(now+dt);
    assert(g.moving == 1 && g.number == 1 && g.start == now);
  }
  g.tick(now+180,x.d);
  assert(!g.moving && g.cool && g.mode == LOCK && g.arm != arm && !strcmp(g.why,"complete"));
  g.beat(now+181);
  assert(!strcmp(g.guide(g.arm,10,150,180,now+181,x.d),"busy"));
  char telemetry[160];
  assert(g.guideDone.id == 1 && g.guideDone.arm == arm && g.guideDone.seq == 10);
  assert(g.guideDone.end == now+180 && !strcmp(g.guideDone.result,"complete"));
  assert(!g.guideDone.append(telemetry, 8, g.number));
  const size_t size = g.guideDone.append(telemetry, sizeof telemetry, g.number);
  assert(size && size == strlen(telemetry));
  assert(strstr(telemetry, "\"result\":\"complete\""));
  for (int dt=200; dt<=800; dt+=50) x.sample(now+dt);
  assert(!strcmp(g.guide(g.arm,10,150,180,now+800,x.d),"stale"));
  g.observe(11, now+799, g.arm);
  assert(!strcmp(g.guide(arm,11,150,180,now+800,x.d),"locked"));
  assert(!strcmp(g.guide(g.arm,11,50,180,now+800,x.d),"accepted"));
  assert(!g.guideDone.append(telemetry, sizeof telemetry, g.number));
  g.stop(now+802,"stop");
  assert(g.guideDone.id == 2 && !strcmp(g.guideDone.result,"stop"));
  g.reset(now+803);
  assert(!g.guideDone.result);
  assert(!g.moving && g.mode==LOCK);
}

int main() {
  wire();
  cutoff(600);
  cutoff(UINT32_MAX-100);
  assert(Trial().step(181)=="invalid" && Trial().step(49)=="invalid");
  assert(Trial().step(150,181)=="invalid" && Trial().step(150,0)=="invalid");
  assert(Trial().step(150,20)=="stale" && Trial().step(150,21)=="accepted");
  Trial x;
  x.g.observe(11,590,x.g.arm);
  assert(x.step()=="stale");
  x.g.observe(10,590,x.g.arm+1);
  assert(x.step()=="stale");
  assert(!x.g.authorize(GUIDED,600,x.d));
  assert(x.step()=="locked");
  Trial y;
  y.d.shake=.05f;
  assert(y.step()=="unsettled");
  y.d.shake=.01f;
  assert(y.step()=="stale");
  Trial z;
  z.d.front.mm+=9;
  assert(z.step()=="unsettled");
  Trial t;
  t.pad.sample(t.g,t.d,600,1,-1,true);
  t.g.observe(11,600,t.g.arm);
  assert(!strcmp(t.g.guide(t.g.arm,11,150,180,600,t.d),"touch"));
  for (int count : {1,2}) {
    Trial touch;
    assert(touch.step()=="accepted");
    touch.pad.sample(touch.g,touch.d,601,count,1,true);
    assert(touch.g.mode==LOCK && !touch.g.moving && touch.g.touches==1);
    touch.g.beat(602);
    assert(!strcmp(touch.g.guideDone.result,"touch"));
    touch.pad.sample(touch.g,touch.d,602,1,1,true);
    assert(!touch.g.moving);
  }
  for (int i=0;i<19;++i) {
    for (bool underway : {false,true}) {
      Trial u;
      auto& g=u.g;
      auto& d=u.d;
      if (underway) assert(u.step()=="accepted");
      switch(i) {
        case 0: d.hit=true;break;
        case 1: d.tilt=true;break;
        case 2: d.lean=true;break;
        case 3: d.fallen=true;break;
        case 4: d.ok=false;break;
        case 5: d.gy=std::numeric_limits<float>::quiet_NaN();break;
        case 6: d.imuAt-=120;break;
        case 7: d.front.at-=120;break;
        case 8: d.front.mm=799;break;
        case 9: d.frontStatus=2;break;
        case 10: d.sonar.mm=799;break;
        case 11: d.sonar.at-=200;break;
        case 12: d.sonar.mm=-1;break;
        case 13: g.hb-=300;break;
        case 14: g.guideTouchAt-=120;break;
        case 15: g.guideLost(600);break;
        case 16: g.reset(600);break;
        case 17: g.linkFault(600,"wifi_lost");break;
        case 18: d.az=0;break;
      }
      if (!underway) assert(u.step()!="accepted");
      g.tick(600,d);
      assert(!g.moving);
      if (underway) assert(g.mode==LOCK);
    }
  }
}
