#pragma once
#include "Common.h"
#include "Sensors.h"
#include <esp_system.h>
esp_websocket_client_handle_t ws;
std::atomic<uint32_t> frameCount(0), closedAt(0);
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
void onWs(void*, esp_event_base_t, int32_t id, void* ptr) {
  if (id == WEBSOCKET_EVENT_CONNECTED || id == WEBSOCKET_EVENT_DISCONNECTED ||
      id == WEBSOCKET_EVENT_ERROR || id == WEBSOCKET_EVENT_CLOSED) {
    if (id == WEBSOCKET_EVENT_CLOSED) closedAt = msNow() | 1u;
    uint32_t tag = id == WEBSOCKET_EVENT_CONNECTED ? (esp_random() | 1u) : 0;
    Guard l;
    if (tag) diagnosticSession = tag;
    LinkEvent event = id == WEBSOCKET_EVENT_CONNECTED ? websocketConnected :
                      id == WEBSOCKET_EVENT_DISCONNECTED ? websocketDisconnected :
                      id == WEBSOCKET_EVENT_ERROR ? websocketError : websocketClosed;
    // This SDK dispatches the send-abort event inline on the task that tried to write.
    if (event == websocketDisconnected && xTaskGetCurrentTaskHandle() == senderTask.load())
      event = websocketSendAborted;
    recordLinkEvent(event);
    gate.reset(msNow());
    outputs();
    current.store(tag);
    return;
  }
  if (id != WEBSOCKET_EVENT_DATA) return;
  auto e = (esp_websocket_event_data_t*)ptr;
  if (e->op_code == 8 && e->payload_offset == 0) {
    Guard l;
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
  Receipt ackPkt = {tag, serial, seq, 0, recv, "invalid"};
  {
    Guard l;
    uint32_t t = msNow();
    if (!tag || tag != current.load() || serial <= gate.serial) return;
    gate.serial = serial;
    if (!strcmp(op, "HB")) {
      gate.beat(t);
      ackPkt.what = "hb";
    } else if (!strcmp(op, "STOP")) {
      gate.stop(t, "stop");
      ackPkt.what = "stop";
    }
#ifdef TINYROVER_BODY_CALIBRATION
    else if (calibrationPage) ackPkt.what = "locked";
#endif
    else if (!strcmp(op, "MOVE"))
      ackPkt.what = gate.fireRemote(key, seq, actionOf(a), ms, ttl, t, dataNow);
    else if (!strcmp(op, "HOLD"))
      ackPkt.what = gate.holdWeb(key, seq, actionOf(a), t, dataNow);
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
  uint32_t tag, arm;
};
QueueHandle_t pictures;

void freePicture(const Image& pic) {
  free(pic.jpg);
  free(pic.color);
}

void encode(void*) {
  auto gray = (uint8_t*)ps_malloc(320 * 240);
  if (!gray) {
    vTaskDelete(nullptr);
    return;
  }
#ifdef TINYROVER_COLOR_REVIEW
  auto rgb = (uint8_t*)ps_malloc(320 * 240 * 2);
  uint32_t lastColor = 0;
#endif
  for (;;) {
    uint32_t begin = msNow(), tag = current.load(), arm;
    bool live;
    {
      Guard l;
      live = gate.linked;
      arm = gate.arm;
    }
    if (!tag || !live) {
      delay(50);
      continue;
    }
    auto f = esp_camera_fb_get();
    if (!f) {
      delay(100);
      continue;
    }
    uint64_t t = uint64_t(f->timestamp.tv_sec) * 1000000ULL + f->timestamp.tv_usec;
    if (f->format != PIXFORMAT_RGB565 || f->len != 320 * 240 * 2 || us() - t > 180000) {
      esp_camera_fb_return(f);
      delay(2);
      continue;
    }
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
    Image pic = {};
    pic.capture = t;
    pic.tag = tag;
    pic.arm = arm;
    if (fmt2jpg(gray, 320 * 240, 320, 240, PIXFORMAT_GRAYSCALE, 65, &pic.jpg, &pic.len) &&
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
    uint32_t elapsed = msNow() - begin;
    delay(elapsed >= 100 ? 1 : 100 - elapsed);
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
  for (;;) {
    delay(2);
    uint32_t tag = current.load();
    auto shut = closedAt.load();
    if (!tag && shut && int32_t(msNow() - shut) > 2300) {
      closedAt = 0;
      if (esp_websocket_client_start(ws) != ESP_OK) closedAt = msNow() | 1u;
    }
    if (!tag) continue;
    Receipt r;
    while (xQueueReceive(receipts, &r, 0)) {
      if (r.session != tag) continue;
      int n = snprintf((char*)packet + 32, 400,
                       "{\"type\":\"ack\",\"session\":%u,\"serial\":%u,\"seq\":%u,\"id\":%u,\"rx_"
                       "us\":%llu,\"result\":\"%s\"}\n",
                       tag, r.serial, r.frame, r.id, (unsigned long long)r.rx, r.what);
      if (!sendPacket(packet, n, tag)) haltLink("send_fail");
    }
    bool linked;
    {
      Guard l;
      linked = gate.linked;
    }
    if (!linked) {
      if (msNow() - lastHello >= 400) {
        lastHello = msNow();
        int n = snprintf((char*)packet + 32, 320,
                         "{\"type\":\"hello\",\"v\":1,\"epoch\":\"%s\",\"session\":%u,\"device\":"
                         "\"%s\",\"camera\":%d,\"reset_reason\":%u}\n",
                         epoch, tag, device, cam, resetReason);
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
    if (!has && msNow() - lastTx < 210) continue;
    lastTx = msNow();
    Gate g;
    Data d;
    ImuPoint points[32];
    uint32_t count, n;
    {
      Guard l;
      g = gate;
      d = dataNow;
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
                 "\"front\":[%d,%u],\"rear\":[%d,%u],\"sonar\":[%d,%u],\"imu_ok\":%d,\"hit\":%d,"
                 "\"tilt\":%d,\"hit_ms\":%u,\"tilt_ms\":%u,"
                 "\"battery\":[%d,%d],\"light\":[%d,%d,%d,%u],\"env\":[%d,%d,%u],\"rssi\":%d,"
                 "\"hub\":%d,\"imu_"
                 "total\":%u,\"imu_drop\":%u,\"imu\":[",
                 has ? "frame" : "state", tag, epoch, seq, (unsigned long long)pic.capture,
                 (unsigned long long)us(), lastTx, g.arm, names[g.mode], g.number, acts[g.moving],
                 acts[g.last], g.frame, g.start, g.ended, g.duration, g.why, d.front.mm, d.front.at,
                 d.rear.mm, d.rear.at, d.sonar.mm, d.sonar.at, d.ok && lastTx - d.imuAt < 120,
                 d.hit, d.tilt, d.hitAt, d.tiltAt, d.bat, d.mV, d.ch0, d.ch1, d.prox, d.lightAt,
                 d.temp100, d.rh100, d.envAt, WiFi.RSSI(), d.hub, count, count - lastSample - n);
    for (unsigned i = 0; i < n; i++) {
      auto& q = points[i];
      used += snprintf(out + used, 160, "%s[%u,%.4f,%.4f,%.4f,%.2f,%.2f,%.2f]", i ? "," : "", q.at,
                       q.ax, q.ay, q.az, q.gx, q.gy, q.gz);
    }
    out[used++] = ']';
    uint32_t reportEnd;
    used += appendLinkHistory(out + used, reported, reportEnd);
    memcpy(out + used, "}\n", 2);
    used += 2;
    if (has) {
      memcpy(out + used, pic.jpg, pic.len);
      frameCount = seq;
      Guard l;
      gate.observe(seq, uint32_t(pic.capture / 1000), pic.arm);
    }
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
  snprintf(epoch, sizeof epoch, "%08X%08X", (unsigned)esp_random(), (unsigned)esp_random());
  receipts = xQueueCreate(20, sizeof(Receipt));
  pictures = xQueueCreate(1, sizeof(Image));
  if (!receipts || !pictures) return false;
  static char url[72];
  snprintf(url, sizeof url, "ws://%s:8765/rover", home.ip);
  esp_websocket_client_config_t cfg = {};
  cfg.uri = url;
  cfg.buffer_size = 4096;
  cfg.task_stack = 8192;
  ws = esp_websocket_client_init(&cfg);
  if (!ws) return false;
  esp_websocket_register_events(ws, WEBSOCKET_EVENT_ANY, onWs, nullptr);
  if (xTaskCreatePinnedToCore(sender, "tx", 11264, nullptr, 3, nullptr, 0) != pdPASS) return false;
  if (cam && xTaskCreatePinnedToCore(encode, "jpeg", 9216, nullptr, 1, nullptr, 1) != pdPASS)
    cam = false;
  return esp_websocket_client_start(ws) == ESP_OK;
}
