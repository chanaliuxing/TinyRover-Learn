#include "../firmware/cores3/TinyRover/OtaPolicy.h"
#include <cassert>
using namespace trUpdate;
struct Fake {
  int fail, stage=0, active=0;
  bool aborted=false;
  explicit Fake(int fail):fail(fail){}
  bool step(){return ++stage!=fail;}
  bool begin(){return step();}
  bool receive(uint8_t*,size_t){return step();}
  bool write(uint8_t*,size_t){return step();}
  void abort(){aborted=true;}
  bool finish(){return step();}
  bool readback(uint8_t*,size_t,uint32_t){return step();}
  bool activate(){if(!step()) return false;active=1;return true;}
};
int main(){
  uint8_t h[44]={'T','R','S','3',0,0,0,2,0,0,4,0};
  assert(accepts(h,1,1024) && !accepts(h,2,1024) && !accepts(h,3,1024));
  assert(!accepts(h,1,1023));
  h[0]=0;assert(!accepts(h,1,1024));
  for(int fail=1;fail<=11;fail++){
    Fake sink(fail);
    bool ok=install(sink,100,h,44);
    assert(ok==(fail==11) && sink.active==ok);
    assert(sink.aborted==(fail>=2 && fail<=7));
  }
  Health health;
  for(unsigned i=1;i<=11;i++)health.ack(i*500,1,i);
  assert(health.ready(5500,1,true));
  assert(!health.ready(5500,2,true) && !health.ready(5500,1,false));
  health.ack(5900,1,11);
  assert(!health.ready(6000,1,true));
  health.ack(6500,1,12);
  assert(!health.ready(6500,1,true));
  health.ack(6600,2,1);
  assert(health.count==1);
  for(unsigned i=1;i<=11;i++)health.ack(0xfffff000u+i*500,3,i);
  assert(health.ready(0xfffff000u+5500,3,true));
  assert(decide(59999,false)==WAIT && decide(59999,true)==ACCEPT);
  assert(decide(60000,false)==ROLLBACK && decide(60000,true)==ROLLBACK);
}
