#include "../firmware/cores3/TinyRover/PanelPower.h"
#include "../firmware/cores3/TinyRover/BatteryIndicator.h"
#include <cassert>
#include <string>

struct Screen {
  int bolts=0;
  void fillTriangle(int a,int,int b,int,int c,int,uint16_t) {
    assert(a>=20 && b>=20 && c>=20 && a<30 && b<30 && c<30);
    ++bolts;
  }
  int x=0, scale=2, fill=0;
  uint16_t ink=0, battery=0;
  std::string label, status;
  void drawRect(int, int, int, int, uint16_t c) { battery=c; }
  void fillRect(int left, int, int w, int, uint16_t c) {
    assert(c==battery);
    if (left==5) fill=w;
  }
  void setTextSize(int s, int=2) { scale=s; }
  void setTextColor(uint16_t c) { ink=c; }
  void setCursor(int left, int y) { assert(y==4); x=left; }
  int textWidth(const char* s) { return int(std::string(s).size())*6*scale; }
  void print(const char* s) {
    if (x==30) {
      assert(ink==battery && x+textWidth(s)<=80);
      label=s;
    } else {
      assert(x>=80 && x+textWidth(s)<=240);
      status=s;
    }
  }
};

int main() {
  PanelPower p;
  p.sample(true,0x20,0x20);
  assert(p.vbus==1 && p.charging==1);
  p.sample(true,0x20,0);
  assert(p.vbus==1 && p.charging==0);
  p.sample(true,0,0x40);
  assert(!p.vbus && !p.charging);
  p.sample(false,0x20,0x20);
  assert(p.vbus==-1 && p.charging==-1);
  PanelIdle idle;
  uint32_t t=UINT32_MAX-3000;
  idle.tick(t,false,false);
  idle.tick(t+9999,false,false);
  assert(!idle.dark);
  idle.tick(t+10000,false,false);
  assert(idle.dark);
  idle.tick(t+10001,true,false);
  assert(!idle.dark && idle.waking);
  idle.tick(t+23000,true,false);
  assert(!idle.dark && idle.waking);
  idle.tick(t+23001,false,false);
  idle.tick(t+23002,true,false);
  assert(!idle.waking);
  idle.tick(t+33002,false,true);
  assert(!idle.dark);
  idle.tick(t+43002,false,false);
  assert(idle.dark);
  Standby s;
  auto at=[&](uint32_t ms,int wanted,int vbus=0,bool busy=false){ return s.tick(t+ms,vbus,busy,wanted); };
  assert(!at(0,1) && !at(299999,0) && !at(300000,1));                    // somebody still looks
  assert(!at(309999,-1) && at(310000,-1) && at(9000000,0));              // rests, for hours, and stays so
  assert(!at(9000001,1) && !at(9300000,1));                              // the console asks: awake at once
  assert(!at(9309999,0) && at(9310000,0));
  assert(at(9310001,0,-1));                                              // unknown power does not wake it
  assert(!at(9310002,0,0,true) && !at(9610001,0) && at(9610002,0));      // a touch, and a full wait again
  assert(!at(9610003,-1,1));                                             // USB power
  for (int vbus : {1,-1}) {   // USB power or an unknown reading: never to rest, and no debt later
    Standby kept;
    kept.tick(t,0,false,0);
    assert(!kept.tick(t+900000,vbus,false,0) && !kept.tick(t+900001,0,false,0));
    assert(kept.tick(t+1200000,0,false,0));
  }
  for (bool charging : {true,false})
  for (int pct=-1; pct<=101; ++pct)
    for (int mv : {-1,0,3800})
      for (auto status : {"CAM LINK LOCAL","CAM OFF LOCK","NO CAM LINK WEB_BENCH","CAM LINK BODY_CAL"}) {
        Screen lcd;
        drawStatusLine(lcd,pct,mv,status,0xffff,charging);
        assert(lcd.bolts==(charging ? 2 : 0));
        bool valid=mv>0 && pct>=0 && pct<=100;
        assert(lcd.status==status && lcd.scale==2);
        assert(lcd.label==(valid ? std::to_string(pct)+"%" : "--%"));
        assert(lcd.battery==(!valid ? 0xbdf7 : pct<=10 ? 0xfa49 : pct<=20 ? 0xff86 : 0x67f0));
        assert(lcd.fill<=18 && (lcd.fill>0)==(valid && pct>0));
        if (valid && pct==100) assert(lcd.fill==(charging ? 11 : 18));
      }
}
