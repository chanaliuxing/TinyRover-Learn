#pragma once
#ifdef ARDUINO_ARCH_ESP32
#include <esp_partition.h>
#endif

// ESP-IDF 4.4.7 Xtensa core format: 20-byte header, ELF32 program headers.
// Verify the 344-byte TCB ABI and task name before using its stack bounds.
// Report offsets only. No register contents, buffers or memory addresses.
static void cameraStackMargin(const esp_core_dump_summary_t& s, char* dest, size_t cap) {
  if (strcmp(s.exc_task,"cam_task") || s.ex_info.exc_cause!=65) return;
  const auto* p=esp_partition_find_first(ESP_PARTITION_TYPE_DATA,ESP_PARTITION_SUBTYPE_DATA_COREDUMP,nullptr);
  uint32_t hdr[5], elf[13];
  if (!p || esp_partition_read(p,0,hdr,sizeof hdr)!=ESP_OK || hdr[0]>p->size ||
      hdr[0]<128 || hdr[1]!=590080 || esp_partition_read(p,20,elf,sizeof elf)!=ESP_OK ||
      elf[0]!=0x464c457f || elf[7]!=52 || (elf[10]>>16)!=32) return;
  for (unsigned i=0; i<(elf[11]&0xffff) && i<128; ++i) {
    uint32_t ph[8];
    if (esp_partition_read(p,72+32*i,ph,sizeof ph)!=ESP_OK) return;
    if (ph[0]!=1 || ph[4]!=344 || ph[1]>hdr[0]-100) continue;
    uint32_t fields[7];
    if (esp_partition_read(p,20+ph[1]+52,fields,sizeof fields)!=ESP_OK ||
        memcmp(&fields[1],"cam_task",9)) continue;
    uint32_t start=fields[0], end=fields[6], sp=s.ex_info.exc_a[1];
    if (end<=start || end-start>16384 || sp<start-1024 || sp>end) return;
    snprintf(dest,cap,",\"stack_margin\":%d,\"stack_span\":%u",
             int32_t(sp-start),unsigned(end-start));
    return;
  }
}
