#pragma once
#include <esp_core_dump.h>
#include "CrashStack.h"

// Read only SDK metadata once. Never export stack memory or the raw dump.
static char lastCrash[420] = {};
static void loadCrashSummary() {
  esp_core_dump_summary_t s = {};
  if (esp_core_dump_get_summary(&s) != ESP_OK) return;
  for (unsigned i=0; i<16; ++i)
    if (!isxdigit(s.app_elf_sha256[i])) return;
  for (char &ch : s.exc_task) {
    if (!ch) break;
    if (!isalnum((unsigned char)ch) && ch!='_') ch='-';
  }
  int n = snprintf(lastCrash,sizeof lastCrash,
      ",\"panic\":{\"elf\":\"%.16s\",\"task\":\"%.16s\",\"cause\":%u,\"pc\":%u,\"bt\":[",
      (char*)s.app_elf_sha256,s.exc_task,unsigned(s.ex_info.exc_cause),unsigned(s.exc_pc));
  for (unsigned i=0; i<s.exc_bt_info.depth && i<16; ++i)
    n += snprintf(lastCrash+n,sizeof lastCrash-n,"%s%u",i?",":"",unsigned(s.exc_bt_info.bt[i]));
  lastCrash[n++]=']';
  cameraStackMargin(s,lastCrash+n,sizeof(lastCrash)-n-1);
  strcat(lastCrash,"}");
}
