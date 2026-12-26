#pragma once
#include <esp_jpeg_enc.h>
#include <esp_heap_caps.h>

// The prebuilt Arduino 2.0.17 camera driver gives cam_task only 2048 bytes.
// Change only this task's stack; keep the SDK's core, priority and handle.
static TaskHandle_t cameraWorker = nullptr;
extern "C" BaseType_t __real_xTaskCreatePinnedToCore(TaskFunction_t, const char*, uint32_t,
                                                    void*, UBaseType_t, TaskHandle_t*, BaseType_t);
extern "C" BaseType_t __wrap_xTaskCreatePinnedToCore(TaskFunction_t fn, const char* name,
    uint32_t stack, void* arg, UBaseType_t priority, TaskHandle_t* handle, BaseType_t core) {
  bool camera = name && strcmp(name, "cam_task")==0;
  if (camera && stack < 6144) stack = 6144;
  auto rc=__real_xTaskCreatePinnedToCore(fn,name,stack,arg,priority,handle,core);
  if (camera && rc==pdPASS && handle) cameraWorker=*handle;
  return rc;
}

class ColorEncoder {
  jpeg_enc_handle_t enc = nullptr;
  uint8_t* aligned = nullptr;
 public:
  bool open() {
    jpeg_enc_config_t cfg = DEFAULT_JPEG_ENC_CONFIG();
    cfg.src_type = JPEG_PIXEL_FORMAT_RGB565_BE;
    cfg.quality = 65;
    cfg.width = 320;
    cfg.height = 240;
    cfg.task_enable = false;
    return jpeg_enc_open(&cfg,&enc)==JPEG_ERR_OK;
  }
  bool encode(const camera_fb_t* frame, uint8_t*& out, size_t& len) {
    const uint8_t* src = frame->buf;
    if (uintptr_t(src)%16) {
      if (!aligned)
        aligned=(uint8_t*)heap_caps_aligned_alloc(16,frame->len,MALLOC_CAP_SPIRAM|MALLOC_CAP_8BIT);
      if (!aligned) return false;
      memcpy(aligned,src,frame->len);
      src=aligned;
    }
    out=(uint8_t*)heap_caps_aligned_alloc(16,65536,MALLOC_CAP_SPIRAM|MALLOC_CAP_8BIT);
    int bytes=0;
    if (!out || jpeg_enc_process(enc,src,frame->len,out,65536,&bytes)!=JPEG_ERR_OK ||
        bytes<=0 || bytes>65536) return false;
    len=bytes;
    return true;
  }
};
