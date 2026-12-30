#pragma once

#ifdef TINYROVER_VOICE
#include "VoiceCore.h"
namespace voice {
extern SocketClose videoClose;
bool dial(bool (*hangUp)());
bool pictureWanted();
}
#endif

// A signed HB opts this session in. Nothing on the image socket is ever
// dispatched to onWs. Its worker owns its socket and all blocking writes,
// and lends its stack to the voice connection while no picture is wanted.
namespace videoLink {
struct Packet {
  uint8_t* bytes;
  size_t size;
  uint32_t session;
  uint64_t capture;
};
QueueHandle_t pending = nullptr;
std::atomic<uint32_t> selected(0);

#if TINYROVER_GUIDE == 1
// Guarded by the same mux as Gate. A selected second socket must be live.
// Its loss never interrupts LOCAL, ROAM or the ordinary web commands.
uint32_t connectedTag = 0;
void guideDisconnect() {
  Guard l;
  connectedTag = 0;
  gate.guideLost(msNow());
  outputs();
}
void guideEvent(void* context, esp_event_base_t, int32_t id, void* ptr) {
  if (id == WEBSOCKET_EVENT_CONNECTED) {
    Guard l;
    connectedTag = *static_cast<const uint32_t*>(context);
  } else if (id == WEBSOCKET_EVENT_DISCONNECTED || id == WEBSOCKET_EVENT_CLOSED ||
             id == WEBSOCKET_EVENT_ERROR ||
             (id == WEBSOCKET_EVENT_DATA && ptr &&
              static_cast<esp_websocket_event_data_t*>(ptr)->op_code == 8)) {
    guideDisconnect();
  }
}
#endif

bool active(uint32_t tag) {
  return tag && tag == current.load() && selected.load() == tag;
}

// Single producer, depth one. Never block control behind a full video socket.
bool offer(const uint8_t* src, size_t len, uint32_t tag, uint64_t capture) {
  if (!active(tag) || !pending || len > 72968) return false;
  Packet p = {static_cast<uint8_t*>(ps_malloc(len+32)), len+32, tag, capture};
  if (!p.bytes) return false;
  memcpy(p.bytes+32, src+32, len);
  Packet old;
  if (xQueueReceive(pending, &old, 0)) free(old.bytes);
  if (xQueueSend(pending, &p, 0)) return true;
  free(p.bytes);
  return false;
}

#ifdef TINYROVER_VOICE
bool waiting() { return active(selected.load()) && uxQueueMessagesWaiting(pending); }
bool hangUp() { return voice::mustHangUp(current.load(), waiting()); }
bool mayCall() {
  return voice::mayCall(current.load(), waiting(), voice::pictureWanted());
}
#endif

void worker(void*) {
  char url[72];
  snprintf(url, sizeof url, "ws://%s:8765/video", hostSwitch::address);
  esp_websocket_client_config_t cfg = {};
  cfg.uri = url;
#ifdef TINYROVER_VOICE
  // Arduino 2.0.17 prefers internal RAM up to and including 4096 bytes. As on the
  // voice socket, let both WebSocket buffers prefer PSRAM, leaving 8 KiB for I2S/Wi-Fi.
  cfg.buffer_size = 4352;
#else
  cfg.buffer_size = 4096;
#endif
  cfg.task_stack = 6144;
  cfg.disable_auto_reconnect = true;
  for (;;) {
    uint32_t tag = selected.load();
    if (!active(tag) || !uxQueueMessagesWaiting(pending)) {
#ifdef TINYROVER_VOICE
      if (mayCall() && voice::dial(hangUp)) continue;   // the picture that ended it goes first
#endif
      delay(40);
      continue;
    }
    auto socket = esp_websocket_client_init(&cfg);
#if TINYROVER_GUIDE == 1
    // tag stays in scope and unchanged until this worker destroys the socket.
    const bool observed = socket && esp_websocket_register_events(
        socket, WEBSOCKET_EVENT_ANY, guideEvent, &tag) == ESP_OK;
    const bool started = observed && esp_websocket_client_start(socket) == ESP_OK;
#else
    const bool started = socket && esp_websocket_client_start(socket) == ESP_OK;
#endif
#ifdef TINYROVER_VOICE
    VideoIdle idle;
    bool retired = false;
#endif
    if (!socket) { delay(500); continue; }
    if (started) {
      auto start = msNow();
      while (active(tag) && !esp_websocket_client_is_connected(socket) && msNow()-start < 4000)
        delay(20);
      while (active(tag) && esp_websocket_client_is_connected(socket)) {
        Packet p;
        const bool received = xQueueReceive(pending, &p, pdMS_TO_TICKS(60));
#ifdef TINYROVER_VOICE
        // Only retire the optional image socket. Keep the queue and worker
        // alive. Both OTA and host trials hold otaLocked for their proof.
        retired = idle.retire(msNow(), received, resting.load(), streamPeriod.load(), otaLocked.load());
        if (retired) break;
#endif
        if (!received) continue;
        bool failed = false;
        if (p.session == tag && active(tag) && us()-p.capture < 300000) {
          failed = !mac(p.bytes+32,p.size-32,p.bytes) ||
              esp_websocket_client_send_bin(socket, reinterpret_cast<const char*>(p.bytes),
                                            p.size, pdMS_TO_TICKS(500)) != int(p.size);
        }
        free(p.bytes);
        if (failed) break;
      }
    }
#if TINYROVER_GUIDE == 1
    guideDisconnect();
#endif
#ifdef TINYROVER_VOICE
    voice::videoClose.run(started, msNow, [socket]() { esp_websocket_client_stop(socket); },
                          []() { delay(200); }, [socket]() { esp_websocket_client_destroy(socket); });
    if (retired) continue;  // no failure backoff on a new frame
#else
    if (started) esp_websocket_client_stop(socket);
    esp_websocket_client_destroy(socket);
#endif
    delay(250);
  }
}
bool start() {
  pending = xQueueCreate(1, sizeof(Packet));
  return pending && xTaskCreatePinnedToCore(worker,"video_tx",6144,nullptr,2,nullptr,0)==pdPASS;
}
}
