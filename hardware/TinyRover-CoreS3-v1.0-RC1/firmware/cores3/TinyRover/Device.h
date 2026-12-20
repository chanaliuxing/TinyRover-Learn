#pragma once
#include "Common.h"
#include "Setup.h"
#include "Camera.h"
#include "Sensors.h"
#include "Link.h"

bool bench = false;
constexpr uint16_t navy = 0x0864, accent = 0x67db;
constexpr int selectorY = 84, padY = 122, padRow = 39, cellWidth = 107;
constexpr int padActions[9] = {5, 1, 6, 3, 0, 4, 7, 2, 8};
void textAt(int x, int y, const char* s, uint16_t c = 0xffff) {
  auto& d = M5.Display;
  d.setTextColor(c);
  d.setCursor(x - d.textWidth(s) / 2, y);
  d.print(s);
}
int padAction(int x, int y) {
  if (x < 0 || x >= 320 || y < padY || y >= padY + 3 * padRow) return -1;
  return padActions[(y - padY) / padRow * 3 + x / cellWidth];
}
void drawControls(Mode mode, int moving) {
  auto& d = M5.Display;
  const char* const selectors[] = {"LOCAL", "WEB ARM", "WEB BENCH", "STOP"};
  const uint16_t colors[] = {mode == LOCAL ? accent : uint16_t(0x21aa),
                             mode == REMOTE ? accent : uint16_t(0x032d),
                             mode == WEB_BENCH ? accent : uint16_t(0x5240), 0xb965};
  d.setTextSize(1);
  for (int i = 0; i < 4; ++i) {
    int x = i * 80;
    d.fillRoundRect(x + 2, selectorY, 75, 34, 6, colors[i]);
    textAt(x + 40, selectorY + 13, selectors[i], colors[i] == accent ? navy : 0xffff);
  }
  d.setTextSize(2);
  for (int i = 0; i < 9; ++i) {
    const int action = padActions[i], x = i % 3 * cellWidth, y = padY + i / 3 * padRow;
    const uint16_t color = action == 0 ? 0xb965 : mode != LOCAL ? 0x2947
                                     : action == moving ? accent : 0x21aa;
    d.fillRoundRect(x + 2, y, cellWidth - 5, padRow - 4, 6, color);
    textAt(x + cellWidth / 2, y + 10, acts[action],
           color == accent ? navy : mode != LOCAL && action != 0 ? 0x9cf3 : 0xffff);
  }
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
  drawControls(LOCK, 0);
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
  lcd.fillRect(0, 0, 320, selectorY, navy);
  snprintf(b, sizeof b, "%s  %s  %s", cam ? "CAM" : "NO CAM", g.linked ? "LINK" : "OFF",
           names[g.mode]);
  textAt(160, 4, b, g.linked ? accent : 0xff86);
  textAt(160, 24, g.mode == LOCAL ? "Hold direction / release" :
                  g.mode == WEB_BENCH || bench ? "BENCH / wheels up" : WiFi.localIP().toString().c_str());
  uint32_t t = msNow();
  snprintf(b, sizeof b, "F %d  B %d  US %d", d.front.fresh(t) ? d.front.mm : -1,
           d.rear.fresh(t) ? d.rear.mm : -1, d.sonar.fresh(t, 350) ? d.sonar.mm : -1);
  textAt(160, 44, b);
  snprintf(b, sizeof b, "IMU %s  %s %s", d.ok && t - d.imuAt < 120 ? "OK" : "WAIT",
           acts[g.moving], g.why);
  textAt(160, 64, b, 0xff86);
  static Mode shownMode = LOCK;
  static int shownMoving = 0;
  if (shownMode != g.mode || shownMoving != g.moving) {
    shownMode = g.mode;
    shownMoving = g.moving;
    drawControls(g.mode, g.moving);
  }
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
    if (e == ARDUINO_EVENT_WIFI_STA_DISCONNECTED) haltLink("wifi_lost");
  });
  textAt(160, 181, "Starting sensors");
  cam = cameraStart();
  startLight();
  xTaskCreatePinnedToCore(ranges, "range", 6144, nullptr, 3, nullptr, 0);
  if (!linkStart()) haltLink("link_error");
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
  static int heldAction = 0;
  static uint32_t display = 0;
  delay(8);
  m5gfx::touch_point_t touch[2];
  const int count = M5.Display.getTouch(touch, 2);
  const int x = count == 1 ? touch[0].x : -1, y = count == 1 ? touch[0].y : -1;
  const int action = padAction(x, y);
  const bool newTouch = count == 1 && !held;
  const int selector = newTouch && x >= 0 && x < 320 && y >= selectorY && y < padY
                           ? x / 80 : -1;
  const bool webReady = (selector == 1 || selector == 2) && !bench && WiFi.isConnected();
  {
    Guard l;
    const uint32_t now = msNow();
    if (count > 1 || selector == 3 || (newTouch && action == 0)) {
      if (gate.mode != LOCK) gate.stop(now, "stop");
    } else if (selector == 0) {
      gate.authorize(LOCAL, now, dataNow);
    } else if (selector == 1) {
      if (webReady && cam) gate.authorize(REMOTE, now, dataNow);
      else gate.stop(now, "need_camera");
    } else if (selector == 2) {
      if (webReady) gate.authorize(WEB_BENCH, now, dataNow);
    } else if (newTouch && action > 0 && gate.mode == LOCAL) {
      heldAction = action;
    }
    if (count != 1 || action != heldAction) heldAction = 0;
    gate.holdLocal(heldAction, now, dataNow);
    outputs();
  }
  held = count != 0;
  if (!bench) sample();
  if (msNow() - display >= 200) {
    display = msNow();
    updateUI();
  }
}
