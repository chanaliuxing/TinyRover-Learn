#include "../firmware/cores3/TinyRover/VideoDemand.h"
#include "../firmware/cores3/TinyRover/RangeRetry.h"
#include <cassert>
int main() {
  VideoDemand d;
  assert(d.period(7, 1, false)==0);
  d.hint(7,0x5452ffff,0xfffffff0);
  assert(d.period(7,12,false)==VideoDemand::pause);
  assert(d.period(7,12,true)==0);
  assert(d.period(8,12,false)==0);
  assert(d.period(7,600,false)==0);
  d.hint(7,0x54520000+1000,900);
  assert(d.period(7,930,false)==1000);
  d.hint(7,0x54520000+75,950);
  assert(d.period(7,960,false)==75);
  d.hint(7,0x54520000+23,960);
  assert(d.period(7,980,false)==0);
  d.hint(7,200,1000);
  assert(d.period(7,1001,false)==0);
  RangeRetry f, r;
  assert(f.due(0) && r.due(0));
  f.start(false,0);
  r.start(true,0);
  assert(!f.due(1999));
  r.last=1950;
  assert(f.due(2000) && !r.due(2000));
  f.start(true,2000);
  assert(!f.due(3000) && !f.running);
  assert(f.due(4000));
  r.last=0xfffffff0;
  assert(!r.due(30) && r.running);
}
