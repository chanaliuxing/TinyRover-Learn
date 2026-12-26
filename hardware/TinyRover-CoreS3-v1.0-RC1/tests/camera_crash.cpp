// Exercise the diagnostic parser with synthetic metadata only, no stack bytes.
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
struct esp_core_dump_summary_t {
  char exc_task[16];
  struct { unsigned exc_cause, exc_a[16]; } ex_info;
};
struct Partition { unsigned size; } partition{65536};
constexpr int ESP_PARTITION_TYPE_DATA=1, ESP_PARTITION_SUBTYPE_DATA_COREDUMP=3, ESP_OK=0;
static unsigned char image[65536];
const Partition* esp_partition_find_first(int,int,const char*) {return &partition;}
int esp_partition_read(const Partition*,unsigned off,void* buf,unsigned n) {
  assert(off<=sizeof(image) && n<=sizeof(image)-off);
  memcpy(buf,image+off,n);
  return ESP_OK;
}
#include "../firmware/cores3/TinyRover/CrashStack.h"
int main() {
  uint32_t header[]={4096,590080,0,0,0}, elf[13]={0x464c457f}, ph[8]={1,512,0,0,344};
  elf[7]=52; elf[10]=32u<<16; elf[11]=2;
  memcpy(image,header,sizeof header);
  memcpy(image+20,elf,sizeof elf);
  memcpy(image+104,ph,sizeof ph);
  uint32_t tcb[7]={4096,0,0,0,0,0,6128};
  memcpy(tcb+1,"cam_task",9);
  memcpy(image+20+512+52,tcb,sizeof tcb);
  esp_core_dump_summary_t s={"cam_task",{65,{0,4112}}};
  char dest[100]={};
  cameraStackMargin(s,dest,sizeof dest);
  assert(!strcmp(dest,",\"stack_margin\":16,\"stack_span\":2032"));
  dest[0]=0;
  s.ex_info.exc_a[1]=1024;
  cameraStackMargin(s,dest,sizeof dest);
  assert(!dest[0]);
  s.ex_info.exc_a[1]=4112;
  image[4]^=1;
  cameraStackMargin(s,dest,sizeof dest);
  assert(!dest[0]);
  image[4]^=1;
  memset(image+104+4,255,4);
  cameraStackMargin(s,dest,sizeof dest);
  assert(!dest[0]);
}
