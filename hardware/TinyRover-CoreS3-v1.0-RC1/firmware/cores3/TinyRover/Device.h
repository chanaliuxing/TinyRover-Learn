#pragma once
#include "Common.h"
#include "Setup.h"
#include "Camera.h"
#include "Sensors.h"
#include "Link.h"

bool bench = false;
constexpr uint16_t navy = 0x0864, accent = 0x67db;
void textAt(int x, int y, const char* s, uint16_t c = 0xffff) {
  auto& d = M5.Display;
  d.setTextColor(c);
  d.setCursor(x - d.textWidth(s) / 2, y);
  d.print(s);
}
void base() {
  auto& d = M5.Display;
  d.fillScreen(navy);
  d.setTextSize(2);
  char b[48];
  if (setupMode) {
    textAt(160, 16, "TinyRover / SETUP", accent);
    textAt(160, 55, device);
    textAt(160, 80, pass, 0xff86);
    textAt(160, 110, "http://192.168.4.1");
    sprintf(b, "BLE PIN  %s", blePin);
    textAt(160, 154, b, accent);
    textAt(160, 205, "Outputs locked");
    return;
  }
  const char* btn[] = {"TEST", "ARM", "STOP", "F B1", "B B2", "L C1", "R C2"};
  for (int i = 0; i < 7; i++) {
    int w = i < 3 ? 106 : 80, x = (i < 3 ? i : i - 3) * w, y = i < 3 ? 120 : 180;
    d.fillRoundRect(x + 2, y, w - 4, 54, 7, i == 2 ? 0xb965 : i == 1 ? 0x032d : 0x21aa);
    textAt(x + w / 2, y + 19, btn[i]);
  }
}
void updateUI() {
  Gate g;
  Data d;
  {
    Guard l;
    g = gate;
    d = dataNow;
  }
  auto& lcd = M5.Display;
  char b[50];
  lcd.fillRect(0, 0, 320, 117, navy);
  snprintf(b, sizeof b, "%s  %s  %s", cam ? "CAM" : "NO CAM", g.linked ? "LINK" : "OFF",
           names[g.mode]);
  textAt(160, 4, b, g.linked ? accent : 0xff86);
  textAt(160, 26, bench ? "BENCH / wheels up" : WiFi.localIP().toString().c_str());
  uint32_t t = msNow();
  snprintf(b, sizeof b, "F %d  B %d  US %d", d.front.fresh(t) ? d.front.mm : -1,
           d.rear.fresh(t) ? d.rear.mm : -1, d.sonar.fresh(t, 350) ? d.sonar.mm : -1);
  textAt(160, 48, b);
  snprintf(b, sizeof b, "IMU %s  A:%02X #%u", d.ok && t - d.imuAt < 120 ? "OK" : "WAIT", d.hub,
           frameCount.load());
  textAt(160, 70, b);
  snprintf(b, sizeof b, "%s  %s", acts[g.last], g.why);
  textAt(160, 92, b, 0xff86);
}
void boot() {
  for (int p : pins) {
    pinMode(p, OUTPUT);
    digitalWrite(p, LOW);
  }
  auto cfg = M5.config();
  cfg.output_power = true;
  M5.begin(cfg);
  for (int p : pins) {
    pinMode(p, OUTPUT);
    digitalWrite(p, LOW);
  }
  auto& lcd = M5.Display;
  if (lcd.width() < lcd.height()) lcd.setRotation(1);
  lcd.setBrightness(140);
  lcd.setTextSize(2);
  lcd.fillScreen(navy);
  textAt(160, 36, "TinyRover 1.0 RC1", accent);
  textAt(160, 90, "Hold TOP: setup");
  textAt(160, 170, "Hold BOTTOM: bench");
  if (xTaskCreatePinnedToCore(safety, "cutoff", 3072, nullptr, 13, nullptr, 1) != pdPASS) {
    textAt(160, 150, "Fault");
    for (;;) delay(1000);
  }
  int touches = 0, offline = 0;
  for (int i = 0; i < 100; i++) {
    M5.update();
    if (M5.Touch.getCount()) {
      if (M5.Touch.getDetail().y < 120)
        touches++;
      else
        offline++;
    }
    delay(25);
  }
  lcd.fillScreen(navy);
  if (offline >= 35 && touches < 35) {
    bench = true;
    base();
    return;
  }
  textAt(160, 144, "Connecting...");
  if (!connectHome(touches >= 35)) {
    base();
    return;
  }
  WiFi.onEvent([](WiFiEvent_t e) {
    if (e == ARDUINO_EVENT_WIFI_STA_DISCONNECTED) halt("wifi_lost");
  });
  textAt(160, 181, "Starting sensors");
  cam = cameraStart();
  startLight();
  xTaskCreatePinnedToCore(ranges, "range", 6144, nullptr, 3, nullptr, 0);
  if (!linkStart()) halt("link_error");
  base();
}
void panel() {
  if (setupMode) {
    web.handleClient();
    if (rebootAt && msNow() - rebootAt >= 1600) ESP.restart();
    delay(4);
    return;
  }
  static bool held = true;
  static uint32_t display = 0;
  delay(3);
  M5.update();
  int n = M5.Touch.getCount();
  if (!n) held = false;
  if (n > 1) {
    halt("stop");
    held = true;
  }
  if (n == 1 && !held) {
    held = true;
    auto t = M5.Touch.getDetail();
    int x = t.x, y = t.y;
    if (x >= 0 && x < 320 && y >= 120 && y < 235) {
      bool connected = !bench && WiFi.isConnected();
      Guard l;
      uint32_t now = msNow();
      if (y >= 180)
        gate.fire(false, gate.arm, 0, x / 80 + 1, 120, 250, now, dataNow);
      else if (x >= 212)
        gate.stop(now, "stop");
      else if (x < 106)
        gate.authorize(LOCAL, now, dataNow);
      else if (cam && connected)
        gate.authorize(REMOTE, now, dataNow);
      else
        gate.stop(now, "need_camera");
      outputs();
      display = 0;
    }
  }
  if (!bench) sample();
  if (msNow() - display >= 200) {
    display = msNow();
    updateUI();
  }
}
