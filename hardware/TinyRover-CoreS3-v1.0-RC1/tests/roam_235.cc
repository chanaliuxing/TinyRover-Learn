// Only for roam_235.py. Preserve both dispatches when Gate renews a lease.
#include <cstdio>
#include <cstdint>
static FILE *out;
static int calls, thrust;
static float candidate;
static bool impact;
static uint32_t epoch;
static int rel(uint32_t t) { return t ? int(t-epoch) : -9999; }

static struct Conditions {
  int start=-1, shut=-1, can=-1, want=-1, back=-1, gone=-1;
  int room=-1,left=-1,stop=-1,launch=-1,rush=-1,starting=-1,jitter=-1;
  float speed=-1,cap=-1,floor=-1;
  void write() const {
    fprintf(out,",%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%.3f,%.3f,%.3f",
            start,shut,can,want,back,gone,room,left,stop,launch,rush,starting,jitter,speed,cap,floor);
  }
} test;

static void sample(uint32_t now,int phase,int f,float v,int on,int ms,int rolling,int tight,
                   uint32_t at,uint32_t then,int l,int c,int r,int prev,int fresh,int settled) {
  // Only the final dispatch at this timestamp drives physics.
  if (calls) {
    for (int i=0;i<19;++i) fputc(',',out);
    fputc('\n',out);
  }
  test = {};
  fprintf(out,"%d,%d,%d,%d,%.3f,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d",
          rel(now),++calls,phase,f,v*1000,on,ms,rolling,tight,rel(at),rel(then),l,c,r,prev,fresh,settled);
}

#include "world.h"
static float ray(const Car& c) { return c.walls.empty() ? -1 : c.ray(c.h); }
static float gap(const Car& c) { return c.walls.empty() ? -1 : c.walls[0].x1-c.x; }
static float ray0,gap0;
static void beginRow(const World& w,uint32_t base,int i) {
  epoch=base; calls=0; impact=false;
  ray0=ray(w.car); gap0=gap(w.car);
  assert(w.t==base+i);
}
static void endRow(const World& w,float before) {
  const auto& c=w.car;
  const auto& d=w.d;
  assert(calls==1 || calls==2);
  fprintf(out,",%d,%d,%d,%d,%d,%d,%d,%d,%.3f,%.3f,%.3f,%d,%d,%.3f,%.3f,%.3f,%.3f,%.3f,%.3f\n",
          d.front.mm,rel(d.front.at),d.frontStatus,d.rear.mm,rel(d.rear.at),d.rearStatus,
          w.g.moving,thrust,before,candidate,c.v,(before>0 && candidate<=0)-(before<0 && candidate>=0),
          int(impact),gap0,gap(c),ray0,ray(c),c.x,c.h);
}
#include "case.h"
int main(int argc,char** argv) {
  assert(argc==2);
  out=fopen(argv[1],"w");
  assert(out);
  fputs("ms,call,phase,f,v_est,on,powered_ms,rolling,tight,eye_ms,prev_ms,L,C,R,prev_C,fresh,settled,"
        "start,shut,can_back,want_back,back_mask,gone,room,left,stop,launch,rush,starting,jitter,v_check,max_v,min_v,"
        "next,power_after,est_after,why,front,front_ms,front_status,rear,rear_ms,rear_status,"
        "action,thrust,v0,v_candidate,v1,cross,contact,gap0,gap1,ray0,ray1,x1,h1\n",out);
  run(235,{"appear",1500,.6f,200,250,.20f,true},0,{});
  return fclose(out)!=0;
}
