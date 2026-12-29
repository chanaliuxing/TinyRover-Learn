#include "../firmware/cores3/TinyRover/VideoDemand.h"
#include "../firmware/cores3/TinyRover/RangeRetry.h"
#include <cassert>
int main() {
  StepPicture p;
  assert(!p.due(0, true, false, 0, 1000));             // no step yet
  assert(!p.due(4, true, true, 1000, 1400));           // still moving
  assert(!p.due(4, true, false, 1000, 1299) && p.due(4, true, false, 1000, 1300));
  assert(!p.due(4, false, false, 1000, 1300) && !p.due(4, true, false, 1000, 4000));
  assert(p.due(4, true, false, 0xffffff00u, 100));     // clock wrap
  p.taken = 4;
  assert(!p.due(4, true, false, 1000, 1300) && p.due(5, true, false, 1000, 1300));
  VideoDemand d;
  assert(d.period(7, 1, false)==0);
  d.hint(7,0x5452ffff,0xfffffff0);
  assert(d.period(7,12,false)==VideoDemand::pause);
  assert(d.period(7,12,true)==0);
  assert(d.period(8,12,false)==0);
  assert(d.period(7,600,false)==0);
  d.hint(7,0x5452ffff,800);
  assert(d.wanted(7,900)==0 && d.wanted(7,1300)==-1 && d.wanted(8,900)==-1 && d.wanted(0,900)==-1);
  d.hint(7,0x54520000+1000,900);
  assert(d.wanted(7,930)==1);
  assert(d.period(7,930,false)==1000);
  d.hint(7,0x54520000+75,950);
  assert(d.period(7,960,false)==75);
  d.hint(7,0x54520000+23,960);
  assert(d.period(7,980,false)==0);
  d.hint(7,200,1000);
  assert(d.period(7,1001,false)==0);
  // Split-video: only close a paused, empty socket, never a slow stream.
  VideoIdle idle;
  const auto pause = VideoDemand::pause;
  assert(!idle.retire(0, false, false, pause, false));
  assert(!idle.retire(2999, false, false, pause, false));
  assert(!idle.retire(3000, true, false, pause, false));  // queued picture wins
  assert(!idle.retire(3100, false, false, pause, false));
  assert(!idle.retire(6100, false, false, 1000, false));
  assert(!idle.retire(9500, false, false, 1000, false));
  assert(!idle.retire(9600, false, false, pause, false));
  assert(!idle.retire(12600, false, false, 0, false));   // forced stream
  assert(!idle.retire(12700, false, false, pause, false));
  assert(idle.retire(15700, false, false, pause, false));
  // A rebuilt connection cannot inherit idle time. Standby survives the
  // gaps between 1 Hz hints, OTA/host trials interrupt the grace period.
  VideoIdle next;
  assert(!next.retire(16000, false, true, pause, false));
  assert(!next.retire(19000, false, true, 0, true));
  assert(!next.retire(23000, false, true, pause, true));
  assert(!next.retire(0xffffff00u, false, true, pause, false));
  assert(!next.retire(2743, false, true, 0, false));
  assert(next.retire(2744, false, true, 0, false));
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
