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
  using S=Standby;
  S s;
  auto at=[&](uint32_t ms,int wanted,int vbus=0,bool busy=false){ return s.tick(t+ms,vbus,busy,wanted); };
  assert(at(0,1)==S::Awake && at(299999,1)==S::Awake && at(300000,1)==S::Asleep);
  assert(at(359999,-1)==S::Asleep && at(360000,-1)==S::Listening);
  assert(at(361000,-1)==S::Listening && at(362000,1)==S::Asleep);        // a page left open does not wake it
  assert(at(422000,-1)==S::Listening && at(424000,0)==S::Asleep);        // now nobody is watching
  assert(at(484000,-1)==S::Listening && at(496000,-1)==S::Asleep);       // the console is away: back to sleep
  assert(at(556000,-1)==S::Listening && at(558000,1)==S::Awake);         // somebody asks for pictures
  assert(at(857999,1)==S::Awake && at(858000,1)==S::Asleep);             // and the next wait is a full one
  assert(at(858100,-1,0,true)==S::Awake && at(1158099,0)==S::Awake);     // a touch
  assert(at(1158100,0)==S::Asleep && at(1158200,-1,-1)==S::Asleep);      // unknown power does not wake it
  assert(at(1158300,-1,1)==S::Awake);                                    // USB power does
  for (int vbus : {1,-1}) {   // USB power or an unknown reading: never to sleep, and no debt later
    S kept;
    kept.tick(t,0,false,0);
    assert(kept.tick(t+900000,vbus,false,0)==S::Awake);
    assert(kept.tick(t+900001,0,false,0)==S::Awake);
    assert(kept.tick(t+1200000,0,false,0)==S::Asleep);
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
