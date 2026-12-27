// Run the same parser and output transitions used by Common/Link, without a radio.
#define TR_ROAM_TEST
#include "../firmware/cores3/TinyRover/RoamWire.h"
#include <cassert>
#include <initializer_list>
#include <cstring>
int main() {
  Gate g;
  Data d;
  d.ok = true; d.az = 1; d.frontStatus = 0; d.rearStatus = 11;
  d.front = {2500,1000}; d.rear = {1100,1000}; d.imuAt = 1000;
  g.beat(1000);
  for (auto a : {"AUTO","L","R","STOP","x",""}) {
    assert(strcmp(roamCommand(g,d,1000,g.arm,1,a,10000,1000,9),"accepted"));
    assert(!g.moving && g.mode == WEB_BENCH);
  }
  assert(!strcmp(roamCommand(g,d,1000,g.arm,2,"FL",10000,1000,9),"accepted"));
  assert(strcmp(roamCommand(g,d,1000,g.arm,2,"B",0,1000,9),"holding"));
  assert(!strcmp(roamCommand(g,d,1000,g.arm,2,"FL",0,1000,9),"holding"));
  g.stop(1001,"stop"); g.beat(1002);
  assert(strcmp(roamCommand(g,d,1002,g.arm,3,"FL",0,1002,9),"accepted"));
  g.roam.legNumber=6;
  char buf[1281];
  for (size_t cap = 0; cap <= 1280; ++cap) {
    memset(buf, '!', sizeof buf);
    size_t n = appendRoam(buf,cap,g);
    assert(buf[cap]=='!' && (!n || n<cap));
    if (cap == 1280) assert(n && buf[n-1]=='}' && strstr(buf,"\"seed\":9"));
  }
  for (int thrust : {1,2}) {
    int actual = thrust, changes = 0;
    auto write = [&](int bit, bool high) {
      assert(bit >= 2); // Never toggle F/B to steer.
      actual = high ? actual | (1<<bit) : actual & ~(1<<bit);
      assert((actual & 12) != 12 && (actual & 3)==thrust);
      ++changes;
    };
    for (int side : {4,0,8,0}) assert(applyRelays(actual,thrust|side,write)==(thrust|side));
    assert(changes==4 && actual==thrust);
  }
  for (int illegal : {3,12,15,-1,16}) {
    int actual=5;
    assert(!applyRelays(actual,illegal,[&](int j,bool on){assert(!on);actual&=~(1<<j);}));
    assert(!actual);
  }
}
