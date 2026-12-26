#include "../firmware/cores3/TinyRover/BatteryIndicator.h"
#include <cassert>
#include <string>

struct Screen {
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
  for (int pct=-1; pct<=101; ++pct)
    for (int mv : {-1,0,3800})
      for (auto status : {"CAM LINK LOCAL","CAM OFF LOCK","NO CAM LINK WEB_BENCH","CAM LINK BODY_CAL"}) {
        Screen lcd;
        drawStatusLine(lcd,pct,mv,status,0xffff);
        bool valid=mv>0 && pct>=0 && pct<=100;
        assert(lcd.status==status && lcd.scale==2);
        assert(lcd.label==(valid ? std::to_string(pct)+"%" : "--%"));
        assert(lcd.battery==(!valid ? 0xbdf7 : pct<=10 ? 0xfa49 : pct<=20 ? 0xff86 : 0x67f0));
        assert(lcd.fill<=18 && (lcd.fill>0)==(valid && pct>0));
        if (valid && pct==100) assert(lcd.fill==18);
      }
}
