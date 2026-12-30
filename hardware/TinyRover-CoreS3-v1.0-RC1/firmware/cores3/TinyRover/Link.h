#pragma once
#include "Common.h"
#include "Sensors.h"
#include "VideoDemand.h"
VideoDemand videoDemand;
StepPicture stepPicture;  // capture task only
std::atomic<uint32_t> streamPeriod(0);
#ifdef TINYROVER_FAST_RGB
#include "FastCamera.h"
#endif
#include <esp_system.h>
#include <esp_wifi.h>
esp_websocket_client_handle_t ws;
std::atomic<uint32_t> frameCount(0);
std::atomic<TaskHandle_t> senderTask(nullptr);
struct Receipt {
  uint32_t session, serial, frame, id;
  uint64_t rx;
  const char* what;
};
QueueHandle_t receipts;
bool mac(const uint8_t* in, size_t n, uint8_t* out) {
  return !mbedtls_md_hmac(mbedtls_md_info_from_type(MBEDTLS_MD_SHA256), (const uint8_t*)home.key,
                          32, in, n, out);
}
#ifdef TINYROVER_OTA_VERSION
#include "Ota.h"
#include "CrashSummary.h"
#endif
#ifdef TINYROVER_RGB_STREAM
#include "VideoLink.h"
#endif
void onWs(void*, esp_event_base_t, int32_t id, void* ptr) {
  if (id == WEBSOCKET_EVENT_CONNECTED || id == WEBSOCKET_EVENT_DISCONNECTED ||
      id == WEBSOCKET_EVENT_ERROR || id == WEBSOCKET_EVENT_CLOSED) {
    uint32_t tag = id == WEBSOCKET_EVENT_CONNECTED ? (esp_random() | 1u) : 0;
    Guard l;
    if (!socketEnabled || socketState.wifiLost || (tag && socketState.failed)) return;
    if (tag) diagnosticSession = tag;
    else socketState.failed = true;
    LinkEvent event = id == WEBSOCKET_EVENT_CONNECTED ? websocketConnected :
                      id == WEBSOCKET_EVENT_DISCONNECTED ? websocketDisconnected :
                      id == WEBSOCKET_EVENT_ERROR ? websocketError : websocketClosed;
    // This SDK dispatches the send-abort event inline on the task that tried to write.
    if (event == websocketDisconnected && xTaskGetCurrentTaskHandle() == senderTask.load())
      event = websocketSendAborted;
    recordLinkEvent(event);
    gate.reset(msNow());
    outputs();
#ifdef TINYROVER_RGB_STREAM
    videoLink::selected.store(0);
#endif
    current.store(tag);
    return;
  }
  if (id != WEBSOCKET_EVENT_DATA) return;
  auto e = (esp_websocket_event_data_t*)ptr;
  if (e->op_code == 8 && e->payload_offset == 0) {
    Guard l;
    if (!socketEnabled || socketState.wifiLost || socketState.failed) return;
    if (!socketState.closing) {
      socketState.closing = true;
      socketState.closeAt = msNow();
    }
#if TINYROVER_GUIDE == 1
    if (gate.mode == GUIDED) {
      gate.stop(msNow(), "disconnect");
      outputs();
    }
#endif
    const auto data = reinterpret_cast<const uint8_t*>(e->data_ptr);
    recordLinkEvent(hostCloseFrame, e->data_len >= 2 ? (uint32_t(data[0]) << 8) | data[1] : 0);
    return;
  }
  if (e->op_code != 2 || e->data_len < 36 || e->data_len > 148 || e->data_len != e->payload_len ||
      e->payload_offset != 0)
    return;
  uint64_t recv = us();
  uint8_t digest[32];
  auto p = (const uint8_t*)e->data_ptr;
  if (!mac(p + 32, e->data_len - 32, digest)) return;
  uint8_t delta = 0;
  for (int j = 0; j < 32; j++) delta |= digest[j] ^ p[j];
  if (delta) return;
  char buf[120] = {}, op[6] = {}, a[6] = {}, extra;
  memcpy(buf, p + 32, e->data_len - 32);
  unsigned tag, serial, seq, key, ms, ttl;
  if (sscanf(buf, "%u %u %5s %u %u %5s %u %u%c", &tag, &serial, op, &seq, &key, a, &ms, &ttl,
             &extra) != 8)
    return;
#if TINYROVER_GUIDE == 1
  const bool guided = !strcmp(op, "GUIDE");
  if (guided && !guideWire(buf, e->data_len - 32, tag, serial, seq, key, ms, ttl)) return;
#endif
  Receipt ackPkt = {tag, serial, seq, 0, recv, "invalid"};
  {
    Guard l;
    uint32_t t = msNow();
    if (!tag || tag != current.load() || socketState.closing || serial <= gate.serial) return;
    gate.serial = serial;
    if (!strcmp(op, "HB")) {
      gate.beat(t);
#ifdef TINYROVER_RGB_STREAM
      if ((key >> 16) == 0x5453u) {
        videoLink::selected.store(tag);
        key = 0x54520000u | (key & 0xffffu);
      }
#endif
      videoDemand.hint(tag, key, t);
#ifdef TINYROVER_OTA_VERSION
      const auto sent=frameCount.load();
      if (trUpdate::trial.load() && !gate.moving && seq && seq<=sent && sent-seq<8)
        trUpdate::health.ack(t,tag,seq);
      if (hostSwitch::trial.load() && !gate.moving && seq && seq<=sent && sent-seq<8)
        hostSwitch::health.ack(t,tag,seq);
#endif
      socketState.heartbeat = true;
      socketState.heartbeatAt = t;
      disconnectJournal.recovered(us() / 1000);
      ackPkt.what = "hb";
    } else if (!strcmp(op, "STOP")) {
      gate.stop(t, "stop");
      ackPkt.what = "stop";
    }
    else if (otaLocked.load() || resting.load()) ackPkt.what = "locked";
#ifdef TINYROVER_BODY_CALIBRATION
    else if (calibrationPage) ackPkt.what = "locked";
#endif
#if TINYROVER_GUIDE == 1
    else if (guided) {
      bool ready = socketEnabled && !socketState.failed && !socketState.wifiLost;
#ifdef TINYROVER_RGB_STREAM
#if TINYROVER_GUIDE_TOF1 == 1
      if (!videoLink::active(tag) || videoLink::connectedTag != tag) ready = false;
#else
      if (videoLink::active(tag) && videoLink::connectedTag != tag) ready = false;
#endif
#elif TINYROVER_GUIDE_TOF1 == 1
      ready = false;
#endif
      ackPkt.what = ready ? gate.guide(key, seq, ms, ttl, t, dataNow) : "locked";
    }
#endif
    else if (!strcmp(op, "MOVE"))
      ackPkt.what = gate.fireRemote(key, seq, actionOf(a), ms, ttl, t, dataNow);
    else if (!strcmp(op, "HOLD"))
      ackPkt.what = gate.holdWeb(key, seq, actionOf(a), t, dataNow);
    else if (!strcmp(op, "STEP"))
      ackPkt.what = gate.stepWeb(key, seq, actionOf(a), ms, ttl, t, dataNow);
    else if (!strcmp(op, "ROAM"))
      ackPkt.what = gate.roamWeb(key, seq, ms, ttl, esp_random(), t, dataNow, a[0] == 'P' ? atoi(a + 1) : 0);     // P25: 25 of 100 by lot
    else if (!strcmp(op, "EYE"))
      ackPkt.what = gate.roamLook(key, seq, ms, ttl, t);
    else if (!strcmp(op, "HOST"))
      ackPkt.what = hostSwitch::ask(key, ms, ttl, t);
    else if (!strcmp(op, "REL"))
      ackPkt.what = gate.releaseWeb(key, seq, t);
    ackPkt.id = gate.number;
    outputs();
  }
  if (xQueueSend(receipts, &ackPkt, 0) != pdTRUE) haltLink("ack_overflow");
}
bool sendPacket(uint8_t* data, size_t len, uint32_t tag) {
  if (!tag || tag != current.load() || !mac(data + 32, len, data)) return false;
  // Brief Wi-Fi backpressure should not immediately tear down the video stream.
  // The independent safety task still enforces the shorter control deadlines.
  constexpr TickType_t writeWait = pdMS_TO_TICKS(500);
  const uint32_t started = msNow();
  if (esp_websocket_client_send_bin(ws, (const char*)data, len + 32, writeWait) == int(len + 32))
    return true;
  Guard l;
  if (diagnosticSession == tag) recordLinkEvent(websocketSendIncomplete, msNow() - started);
  return false;
}
struct Image {
  uint8_t* jpg = nullptr;
  size_t len = 0;
  uint8_t* color = nullptr;
  size_t colorLen = 0;
  uint64_t capture;
#ifdef TINYROVER_RGB_STREAM
  uint32_t fbUs, jpegUs, cameraStack;
  uint64_t encodedAt;
#endif
  uint32_t tag, arm;
};
QueueHandle_t pictures;

void freePicture(const Image& pic) {
  free(pic.jpg);
  free(pic.color);
}

void encode(void*) {
#ifdef TINYROVER_RGB_STREAM
#ifdef TINYROVER_COLOR_REVIEW
#error "RGB stream already supplies full-rate color"
#endif
#ifdef TINYROVER_FAST_RGB
  ColorEncoder compressor;
  if (!compressor.open()) { vTaskDelete(nullptr); return; }
#else
  constexpr size_t rgbBytes = 320 * 240 * 2;
#endif
#else
  auto gray = (uint8_t*)ps_malloc(320 * 240);
  if (!gray) {
    vTaskDelete(nullptr);
    return;
  }
#ifdef TINYROVER_COLOR_REVIEW
  auto rgb = (uint8_t*)ps_malloc(320 * 240 * 2);
  uint32_t lastColor = 0;
#endif
#endif
  uint32_t lastCapture = 0;
  for (;;) {
#ifdef TINYROVER_OTA_VERSION
    if (trUpdate::parkCamera.load()) {
      trUpdate::cameraParked.store(true);
      for (;;) delay(1000);
    }
#endif
    uint32_t begin = msNow(), tag = current.load(), arm;
    bool live;
    uint16_t period;
    uint32_t stepDue = 0;
    {
      Guard l;
      live = gate.linked;
      arm = gate.arm;
      period = videoDemand.period(tag, begin, (gate.moving && !gate.stepping) ||
                                  gate.mode == BODY_CALIBRATION || gate.mode == ROAM || otaLocked.load());
      if (period > 1 && stepPicture.due(gate.stepNumber, gate.stepNumber == gate.number, gate.moving,
                                        gate.ended, begin)) {
        stepDue = gate.stepNumber;
        period = 1;
      }
#ifdef TINYROVER_BODY_CALIBRATION
      if (calibrationPage && period < 200) period = 200;
#endif
    }
    streamPeriod.store(period);
    if (!tag || !live || resting.load()) {
      delay(50);
      continue;
    }
    // Pace before acquisition and compression. Keep the camera task responsive to
    // OTA parking, wake-up requests and local control even in telemetry-only mode.
    if (period == VideoDemand::pause || begin - lastCapture < period) {
      delay(period >= 200 ? 12 : 2);
      continue;
    }
    auto f = esp_camera_fb_get();
    if (!f) {
      delay(100);
      continue;
    }
#ifdef TINYROVER_OTA_VERSION
    if (trUpdate::pauseForCommit.load()) {
#ifdef TINYROVER_FAST_RGB
      // Quiesce both raw frame slots during otadata erase.
      auto other = esp_camera_fb_get();
      if (!other) { esp_camera_fb_return(f); continue; }
#endif
      trUpdate::bufferHeld.store(true);
      while (trUpdate::pauseForCommit.load()) delay(2);
      trUpdate::bufferHeld.store(false);
#ifdef TINYROVER_FAST_RGB
      esp_camera_fb_return(other);
#endif
      esp_camera_fb_return(f);
      continue; // discard this frame, never report it as fresh after the pause
    }
#endif
    uint64_t t = uint64_t(f->timestamp.tv_sec) * 1000000ULL + f->timestamp.tv_usec;
    if (f->format != PIXFORMAT_RGB565 || f->len != 320 * 240 * 2 || us() - t > (period ? 100000 : 180000)) {
      esp_camera_fb_return(f);
      delay(2);
      continue;
    }
#ifdef TINYROVER_RGB_STREAM
    // Encode directly from the one driver-owned buffer. Returning it early
    // would queue the next exposure while this frame was still being encoded.
    const uint64_t acquired = us();
    lastCapture = begin;
    if (stepDue) stepPicture.taken = stepDue;
#else
    for (int i = 0; i < 320 * 240; i++) {
      uint16_t c = (uint16_t(f->buf[2 * i]) << 8) | f->buf[2 * i + 1];
      gray[i] =
          uint8_t((77 * ((c >> 11) * 8) + 150 * (((c >> 5) & 63) * 4) + 29 * ((c & 31) * 8)) >> 8);
    }
#ifdef TINYROVER_COLOR_REVIEW
    const bool sampleColor = rgb && begin - lastColor >= 1000;
    if (sampleColor) memcpy(rgb, f->buf, f->len);
#endif
    esp_camera_fb_return(f);
#endif
    Image pic = {};
    pic.capture = t;
    pic.tag = tag;
    pic.arm = arm;
#ifdef TINYROVER_RGB_STREAM
#ifdef TINYROVER_FAST_RGB
    bool encoded = compressor.encode(f,pic.jpg,pic.len);
    if (cameraWorker) pic.cameraStack=uxTaskGetStackHighWaterMark(cameraWorker);
#else
    bool encoded = fmt2jpg(f->buf, rgbBytes, 320, 240, PIXFORMAT_RGB565, 65, &pic.jpg, &pic.len);
#endif
    esp_camera_fb_return(f);
    pic.encodedAt = us();
    pic.fbUs = acquired - t;
    pic.jpegUs = pic.encodedAt - acquired;
#else
    bool encoded = fmt2jpg(gray, 320 * 240, 320, 240, PIXFORMAT_GRAYSCALE, 65, &pic.jpg, &pic.len);
#endif
    if (encoded && pic.jpg &&
        pic.len >= 4 && pic.len < 65000 && pic.jpg[pic.len - 2] == 255 &&
        pic.jpg[pic.len - 1] == 217) {
#ifdef TINYROVER_COLOR_REVIEW
      if (sampleColor) {
        lastColor = begin;
        fmt2jpg(rgb, 320 * 240 * 2, 320, 240, PIXFORMAT_RGB565, 65, &pic.color, &pic.colorLen);
      }
#endif
      if (!xQueueSend(pictures, &pic, 0)) {
        Image old;
        if (xQueueReceive(pictures, &old, 0)) freePicture(old);
        if (!xQueueSend(pictures, &pic, 0)) freePicture(pic);
      }
    } else
      freePicture(pic);
#ifdef TINYROVER_FAST_RGB
    delay(1);
#else
    uint32_t elapsed = msNow() - begin;
    delay(elapsed >= 100 ? 1 : 100 - elapsed);
#endif
  }
}
char epoch[20];
size_t appendLinkHistory(char* out, uint32_t reported, uint32_t& end) {
  LinkRecord history[linkHistorySize];
  {
    Guard l;
    end = linkRecordNumber;
    if (end == reported) return 0;
    memcpy(history, linkHistory, sizeof history);
  }
  const uint32_t first = end > linkHistorySize ? end - linkHistorySize + 1 : 1;
  constexpr size_t limit = 1024;
  size_t used = snprintf(out, limit, ",\"link_events\":[");
  for (uint32_t n = first; n <= end; ++n) {
    const LinkRecord& r = history[(n - 1) % linkHistorySize];
    used += snprintf(out + used, limit - used, "%s[%lu,%lu,%lu,%lu,%lu]",
                     n == first ? "" : ",", (unsigned long)r.number, (unsigned long)r.at,
                     (unsigned long)r.session, (unsigned long)r.event, (unsigned long)r.detail);
  }
  out[used++] = ']';
  return used;
}

// The state behind this very picture, and the last legs again and again, so that a gap in the
// link loses none of them. A leg: number, phase, steering, start, end, ms until it rolled, why.
size_t appendRoam(char* out, size_t room, const Gate& g) {
  if (!g.roamRun) return 0;
  const Roam& r = g.roam;
  size_t used = snprintf(out, room, ",\"roam\":{\"run\":%u,\"at\":%u,\"why\":\"%s\",\"phase\":%u,\"steer\":%d,"
                         "\"speed\":%d,\"behind\":%d,\"backs\":%d,\"stuck\":%d,\"bumps\":%d,\"gain\":%d,\"tight\":%d,\"turned\":%d,\"touch\":%u,\"eye\":[%u,%d,%d,%d],\"legs\":[",
                         unsigned(g.roamRun), unsigned(g.roamAt), g.roamWhy, unsigned(r.phase),
                         r.turning(), int(r.v * 1000), r.behind, r.backs, r.stuck, r.bumps, int(r.gain * 1e6f), int(r.tight), int(r.turned), unsigned(g.touches),
                         unsigned(r.eyeAt), r.eye[0], r.eye[1], r.eye[2]);
  const uint32_t first = r.legNumber > Roam::legs ? r.legNumber - Roam::legs + 1 : 1;
  for (uint32_t i = first; i <= r.legNumber; ++i) {
    const Roam::Leg& l = r.log[i % Roam::legs];
    used += snprintf(out + used, room - used, "%s[%u,%u,%u,%u,%u,%u,%u]", i == first ? "" : ",",
                     unsigned(l.number), l.phase, l.steer, unsigned(l.start), unsigned(l.end), l.rolled, l.why);
  }
  used += snprintf(out + used, room - used, "]");
  // Only when it was asked for: how often the lot decides, and for the same legs what it drew (Roam.h, Leg::drawn).
  if (r.pick) {
    used += snprintf(out + used, room - used, ",\"pick\":%d,\"drawn\":[", r.pick);
    for (uint32_t i = first; i <= r.legNumber; ++i)
      used += snprintf(out + used, room - used, "%s%u", i == first ? "" : ",", r.log[i % Roam::legs].drawn);
    used += snprintf(out + used, room - used, "]");
  }
  return used + snprintf(out + used, room - used, "}");
}

bool initSocket() {
  if (ws) return true;
  static char url[72];
  snprintf(url, sizeof url, "ws://%s:8765/rover", hostSwitch::address);
  esp_websocket_client_config_t cfg = {};
  cfg.uri = url;
#ifdef TINYROVER_RGB_STREAM
  // Most QVGA color JPEGs plus telemetry exceed the old 4 KiB fragment.
  cfg.buffer_size = 8192;
#else
  cfg.buffer_size = 4096;
#endif
  cfg.task_stack = 8192;
  cfg.disable_auto_reconnect = true;
  ws = esp_websocket_client_init(&cfg);
  if (!ws) return false;
  if (esp_websocket_register_events(ws, WEBSOCKET_EVENT_ANY, onWs, nullptr) == ESP_OK)
    return true;
  esp_websocket_client_destroy(ws);
  ws = nullptr;
  return false;
}

void persistDisconnect(void*) {
  for (;;) {
    delay(200);
    DisconnectHistory snapshot;
    uint32_t revision;
    {
      Guard l;
      if (!disconnectJournal.pending(us() / 1000)) continue;
      snapshot = disconnectJournal.history;
      revision = disconnectJournal.revision;
    }
    Preferences nvs;
    if (nvs.begin("trnet", false) &&
        nvs.putBytes("history", &snapshot, sizeof snapshot) == sizeof snapshot) {
      Guard l;
      disconnectJournal.committed(revision);
    }
  }
}

constexpr size_t disconnectJsonSize = 320;

size_t formatDisconnect(char* out, const DisconnectRecord& r) {
  return snprintf(out, disconnectJsonSize,
                  "{\"boot\":\"%08X%08X\",\"session\":%u,"
                  "\"first_ms\":%llu,\"first\":%u,\"first_detail\":%u,\"last_ms\":%llu,"
                  "\"last\":%u,\"last_detail\":%u,\"recovered_ms\":%llu}",
                  r.bootHigh, r.bootLow, r.session, (unsigned long long)r.firstMs,
                  unsigned(r.first), r.firstDetail, (unsigned long long)r.lastMs,
                  unsigned(r.last), r.lastDetail, (unsigned long long)r.recoveredMs);
}

size_t appendDisconnect(char* out, size_t room) {
  DisconnectHistory history;
  {
    Guard l;
    history = disconnectJournal.history;
  }
  if (!history.count) return 0;

  // Preserve the existing field and add history only if it fits the host header limit.
  constexpr char latestField[] = ",\"last_disconnect\":";
  constexpr char historyField[] = ",\"disconnect_history\":[";
  char record[disconnectJsonSize];
  size_t len = formatDisconnect(record, history.records[history.count - 1]);
  constexpr size_t latestPrefix = sizeof latestField - 1;
  if (latestPrefix + len > room) return 0;
  memcpy(out, latestField, latestPrefix);
  memcpy(out + latestPrefix, record, len);
  const size_t latestEnd = latestPrefix + len;
  size_t used = latestEnd;
  constexpr size_t historyPrefix = sizeof historyField - 1;
  if (room - used <= historyPrefix) return latestEnd;
  memcpy(out + used, historyField, historyPrefix);
  used += historyPrefix;
  for (unsigned i = 0; i < history.count; ++i) {
    len = formatDisconnect(record, history.records[i]);
    if (room - used < len + (i != 0) + 1) return latestEnd;
    if (i) out[used++] = ',';
    memcpy(out + used, record, len);
    used += len;
  }
  out[used++] = ']';
  return used;
}

bool serviceConnection(LinkRecovery& recovery) {
  LinkRecovery::Decision decision = {LinkRecovery::idle};
  {
    const bool hasIp = WiFi.isConnected();
    Guard l;
    decision = recovery.step(msNow(), hasIp, socketState);
    if (decision.action == LinkRecovery::stopSocket) {
      if (decision.reason) recordLinkEvent(decision.reason);
      socketEnabled = false;
      current.store(0);
      gate.reset(msNow());
      outputs();
    } else if (decision.action == LinkRecovery::startSocket) {
      socketState = {};
      socketEnabled = true;
    }
  }
  switch (decision.action) {
    case LinkRecovery::reconnectWifi:
      if (!WiFi.isConnected()) WiFi.reconnect();
      break;
    case LinkRecovery::renewWifi: {
      bool still;                          // driving by touch needs no Wi-Fi: leave it alone
      { Guard l; still = !gate.moving && gate.mode != ROAM; }
      if (still && !otaLocked.load()) WiFi.reconnect();
      break;
    }
    case LinkRecovery::startSocket:
      if (!initSocket() || esp_websocket_client_start(ws) != ESP_OK) {
        Guard l;
        socketState.failed = true;
        recordLinkEvent(websocketStartFailed);
      }
      break;
    case LinkRecovery::stopSocket:
      // Outside the SDK event task. The task may already have exited after a
      // close timeout, in which case stop may report that it isn't running.
      if (ws) esp_websocket_client_stop(ws);
      break;
    default:
      break;
  }
  return decision.action == LinkRecovery::idle;
}

void sender(void*) {
  uint8_t* packet = (uint8_t*)ps_malloc(73000);
  if (!packet && !cam) packet = (uint8_t*)malloc(8200);
  if (!packet) {
    vTaskDelete(nullptr);
    return;
  }
  senderTask.store(xTaskGetCurrentTaskHandle());
  uint32_t lastHello = 0, lastTx = 0, lastSample = 0, serial = 0;
  uint32_t reported = 0, reportSession = 0;
  const unsigned resetReason = unsigned(esp_reset_reason());
  LinkRecovery recovery;
  for (;;) {
    delay(2);
    if (resting.load()) delay(18);
    senderAt.store(msNow() | 1);
    if (!serviceConnection(recovery)) continue;
    uint32_t tag = current.load();
    if (!tag) continue;
    Receipt r;
    while (xQueueReceive(receipts, &r, 0)) {
      if (r.session != tag) continue;
      int n = snprintf((char*)packet + 32, 400,
                       "{\"type\":\"ack\",\"session\":%u,\"serial\":%u,\"seq\":%u,\"id\":%u,\"rx_"
                       "us\":%llu,\"result\":\"%s\"}\n",
                       tag, r.serial, r.frame, r.id, (unsigned long long)r.rx, r.what);
#ifdef TINYROVER_RGB_STREAM
      if (videoLink::active(tag) && !strcmp(r.what,"hb")) {
        Gate g;
        Data d;
        uint32_t now;
        bool locked;
        {
          Guard l;
          g = gate;
          d = dataNow;
          now = msNow();
          locked = otaLocked.load() || resting.load();
#ifdef TINYROVER_BODY_CALIBRATION
          locked = locked || calibrationPage;
#endif
        }
        n -= 2;  // Replace closing brace and newline.
        n += snprintf((char*)packet+32+n, 320,
          ",\"pad\":{\"mode\":\"%s\",\"arm\":%u,\"active\":\"%s\",\"ms\":%u,"
          "\"imu_ok\":%d,\"hit\":%d,\"tilt\":%d,\"locked\":%d,\"rest\":%d}}\n",
          names[g.mode],g.arm,acts[g.moving],now,d.ok && now-d.imuAt<120,d.hit,d.tilt,locked,int(resting.load()));
      }
#endif
      if (!sendPacket(packet, n, tag)) haltLink("send_fail");
    }
    bool linked;
    {
      Guard l;
      // At rest the console speaks once a second, slower than the gate's limit.
      linked = gate.linked || (resting.load() && socketState.heartbeat);
    }
    if (!linked) {
      if (msNow() - lastHello >= 400) {
        lastHello = msNow();
        int n = snprintf((char*)packet + 32, 320,
                         "{\"type\":\"hello\",\"v\":1,\"epoch\":\"%s\",\"session\":%u,\"device\":"
                         "\"%s\",\"camera\":%d,\"video_hint\":1,\"upright\":%d,\"step\":%u,\"reset_reason\":%u}\n",
                         epoch, tag, device, cam, cameraUpright, unsigned(Gate::stepMax), resetReason);
#if TINYROVER_GUIDE == 1
        if (n <= 2 || n >= 320 || size_t(n - 2) + sizeof guideHello > 320) continue;
        n -= 2;
        memcpy((char*)packet+32+n, guideHello, sizeof guideHello);
        n += sizeof guideHello - 1;
#endif
#ifdef TINYROVER_RGB_STREAM
        n -= 2;
        n += snprintf((char*)packet+32+n,80,",\"video_channel\":1,\"roam\":2,\"pick\":1,\"other\":\"%u.%u.%u.%u\"}\n",
                      unsigned(hostSwitch::record.other >> 24), unsigned(hostSwitch::record.other >> 16 & 255),
                      unsigned(hostSwitch::record.other >> 8 & 255), unsigned(hostSwitch::record.other & 255));
#endif
#ifdef TINYROVER_OTA_VERSION
        if (n>2 && n<340)
          n=n-2+snprintf((char*)packet+32+n-2,580,",\"ota\":\"" TR_BUILD_ID "\",\"trial\":%u,\"mirror\":%d%s}\n",
                         unsigned(trUpdate::trial.load() || hostSwitch::trial.load()), cameraMirror, lastCrash);
#endif
        sendPacket(packet, n, tag);
      }
      continue;
    }
    if (reportSession != tag) {
      reported = 0;
      reportSession = tag;
    }
    Image pic = {};
    bool has = xQueueReceive(pictures, &pic, 0);
    if (has && (pic.tag != tag || us() - pic.capture > 300000)) {
      freePicture(pic);
      continue;
    }
    if (!has && msNow() - lastTx < (resting.load() ? 2000 : 210)) continue;
    lastTx = msNow();
    Gate g;
    Data d;
    PanelPower power;
    ImuPoint points[32];
    uint32_t count, n;
    {
      Guard l;
      g = gate;
      d = dataNow;
      power = panelPower;
      count = samples;
      n = min(uint32_t(32), count - lastSample);
      for (uint32_t j = 0; j < n; j++) points[j] = hist[(count - n + j) % 32];
    }
    lastTx = msNow();
    uint32_t seq = has ? ++serial : 0;
    char* out = (char*)packet + 32;
    int used =
        snprintf(out, 2400,
                 "{\"type\":\"%s\",\"session\":%u,\"epoch\":\"%s\",\"seq\":%u,\"capture_us\":%llu,"
                 "\"send_us\":%llu,\"ms\":%u,"
                 "\"arm\":%u,\"mode\":\"%s\",\"id\":%u,\"active\":\"%s\",\"last\":\"%s\",\"action_"
                 "seq\":%u,\"start\":%u,\"end\":%u,\"duration\":%u,\"why\":\"%s\","
                 "\"front\":[%d,%u],\"front_status\":%d,\"rear\":[%d,%u],\"rear_status\":%d,\"sonar\":[%d,%u],\"imu_ok\":%d,\"hit\":%d,"
                 "\"tilt\":%d,\"lean\":%d,\"shake\":%.3f,\"hit_ms\":%u,\"tilt_ms\":%u,"
                 "\"battery\":[%d,%d],\"charging\":%d,\"vbus\":%d,\"backlight\":%d,\"light\":[%d,%d,%d,%u],\"env\":[%d,%d,%u],\"rssi\":%d,\"ram\":[%u,%u,%u],\"voice\":%d,"
                 "\"hub\":%d,\"video_ms\":%u,\"imu_"
                 "total\":%u,\"imu_drop\":%u,\"imu\":[",
                 has ? "frame" : "state", tag, epoch, seq, (unsigned long long)pic.capture,
                 (unsigned long long)us(), lastTx, g.arm, names[g.mode], g.number, acts[g.moving],
                 acts[g.last], g.frame, g.start, g.ended, g.duration, g.why, d.front.mm, d.front.at, d.frontStatus,
                 d.rear.mm, d.rear.at, d.rearStatus, d.sonar.mm, d.sonar.at, d.ok && lastTx - d.imuAt < 120,
                 d.hit, d.tilt, d.lean, d.shake, d.hitAt, d.tiltAt, d.bat, d.mV, power.charging, power.vbus, power.backlight,
                 d.ch0, d.ch1, d.prox, d.lightAt,
                 d.temp100, d.rh100, d.envAt, WiFi.RSSI(),
                 unsigned(heap_caps_get_free_size(MALLOC_CAP_INTERNAL | MALLOC_CAP_DMA)),
                 unsigned(heap_caps_get_minimum_free_size(MALLOC_CAP_INTERNAL | MALLOC_CAP_DMA)),
                 unsigned(ramBlock.load()), voiceState.load(), d.hub, unsigned(streamPeriod.load()), count, count - lastSample - n);
    for (unsigned i = 0; i < n; i++) {
      auto& q = points[i];
      used += snprintf(out + used, 160, "%s[%u,%.4f,%.4f,%.4f,%.2f,%.2f,%.2f]", i ? "," : "", q.at,
                       q.ax, q.ay, q.az, q.gx, q.gy, q.gz);
    }
    out[used++] = ']';
#ifdef TINYROVER_RGB_STREAM
    if (has)
      used += snprintf(out + used, 128, ",\"fb_us\":%u,\"jpeg_us\":%u,\"cam_stack\":%u,\"queue_us\":%u",
                       pic.fbUs, pic.jpegUs, pic.cameraStack, unsigned(us() - pic.encodedAt));
#endif
    used += appendRoam(out + used, 800, g);
    uint32_t reportEnd;
    used += appendLinkHistory(out + used, reported, reportEnd);
    constexpr int hostHeaderLimit = 7600;
#if TINYROVER_GUIDE == 1
#if TINYROVER_GUIDE_TOF1 == 1
    if (used < hostHeaderLimit - 24)
      used += snprintf(out + used, 24, ",\"sonar_seen\":%d", int(d.sonarSeen));
#endif
    if (used < hostHeaderLimit - 1)
      used += g.guideDone.append(out + used, hostHeaderLimit - used - 1, g.number);
#endif
    if (used < hostHeaderLimit - 1)
      used += appendDisconnect(out + used, hostHeaderLimit - used - 1);
    memcpy(out + used, "}\n", 2);
    used += 2;
    if (has) {
      memcpy(out + used, pic.jpg, pic.len);
      frameCount = seq;
      Guard l;
      gate.observe(seq, uint32_t(pic.capture / 1000), pic.arm);
    }
#ifdef TINYROVER_RGB_STREAM
    if (has && videoLink::active(tag)) {
      if (videoLink::offer(packet, used+pic.len, tag, pic.capture)) {
        lastSample = count;
        reported = reportEnd;
      }
      freePicture(pic);
      continue;
    }
#endif
    if (!sendPacket(packet, used + pic.len, tag))
      haltLink("send_fail");
    else {
      lastSample = count;
      reported = reportEnd;
#ifdef TINYROVER_COLOR_REVIEW
      if (pic.color && pic.colorLen >= 4 && pic.colorLen < 65000 &&
          pic.color[pic.colorLen - 2] == 255 && pic.color[pic.colorLen - 1] == 217) {
        const int header = snprintf(out, 192,
                                    "{\"type\":\"color_sample\",\"session\":%u,\"epoch\":\"%s\","
                                    "\"seq\":%u,\"capture_us\":%llu}\n",
                                    tag, epoch, seq, (unsigned long long)pic.capture);
        memcpy(out + header, pic.color, pic.colorLen);
        if (!sendPacket(packet, header + pic.colorLen, tag)) haltLink("send_fail");
      }
#endif
    }
    freePicture(pic);
  }
}
bool linkStart() {
  const uint32_t bootHigh = esp_random(), bootLow = esp_random();
  snprintf(epoch, sizeof epoch, "%08X%08X", bootHigh, bootLow);
  DisconnectHistory previous;
  DisconnectRecord legacy;
  Preferences nvs;
  if (nvs.begin("trnet", true)) {
    if (nvs.getBytesLength("history") == sizeof previous &&
        nvs.getBytes("history", &previous, sizeof previous) != sizeof previous)
      previous = {};
    if (!previous.valid() && nvs.getBytesLength("last") == sizeof legacy &&
        nvs.getBytes("last", &legacy, sizeof legacy) != sizeof legacy)
      legacy = {};
  }
  nvs.end();
  {
    Guard l;
    disconnectJournal.begin(bootHigh, bootLow, previous, legacy);
    journalReady = true;
    if (socketState.wifiLost) recordLinkEvent(wifiUnavailable);
  }
  receipts = xQueueCreate(20, sizeof(Receipt));
  pictures = xQueueCreate(1, sizeof(Image));
  if (!receipts || !pictures) return false;
#ifdef TINYROVER_RGB_STREAM
  if (!videoLink::start()) return false;
#endif
  if (xTaskCreatePinnedToCore(persistDisconnect, "link_nvs", 3072, nullptr, 1, nullptr, 1) != pdPASS)
    log_e("Cannot start disconnect journal task");
  if (xTaskCreatePinnedToCore(sender, "tx", 11264, nullptr, 3, nullptr, 0) != pdPASS) return false;
  if (cam && xTaskCreatePinnedToCore(encode, "jpeg", 9216, nullptr, 1, nullptr, 1) != pdPASS)
    cam = false;
  return true;
}
