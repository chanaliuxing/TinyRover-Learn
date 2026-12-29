#pragma once
#include "Common.h"
#include "Setup.h"
#include "Camera.h"
#include "Sensors.h"
#include "Link.h"
#ifdef TINYROVER_BODY_CALIBRATION
#include "BodyCalibration.h"
#include "BodyModelStore.h"
// The physical F/B mapping, dual reference and these limits must be confirmed at the vehicle.
constexpr uint32_t bodyProfile = 1;
BodyModel bodyModel({8, 12, 5, 4, 2, 3, 10, 4, 2500});
BodyCalibration bodyCalibration(bodyModel);
const char* bodyStorage = "EMPTY";
#endif

#include "BatteryIndicator.h"
#include "LocalPad.h"

// The internal bus is shared with touch, light and power. Never wait for it
// under Guard. The cutoff task stays above this task and never takes this mutex.
SemaphoreHandle_t sensorBus = nullptr;
#ifdef TINYROVER_VOICE
#include "Voice.h"
bool waitingForIP = false;  // configured station, still waiting for its first address
#endif
bool bench = false;
void inertialLoop(void*) {
  const TickType_t period = pdMS_TO_TICKS(15);
  TickType_t tick = xTaskGetTickCount();
  for (;;) {
    if (!otaLocked.load() && xSemaphoreTake(sensorBus, pdMS_TO_TICKS(5)) == pdTRUE) {
      sampleImu();
      xSemaphoreGive(sensorBus);
#ifdef TINYROVER_BODY_CALIBRATION
      Guard l;
      if (calibrationPage) bodyCalibration.observeImu(dataNow);
#endif
    }
    // Skip missed slots, never synthesize samples to cover a real gap.
    TickType_t now = xTaskGetTickCount();
    if (now - tick >= period) tick = now;
    vTaskDelayUntil(&tick, period);
  }
}
constexpr uint16_t navy = 0x0864, accent = 0x67db;
constexpr int padY = 86, padRow = 51, cellWidth = 107;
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
void drawControls(Mode mode, int moving, int only = 0) {
  auto& d = M5.Display;
  for (int i = 0; i < 9; ++i) {
    const int action = padActions[i], x = i % 3 * cellWidth, y = padY + i / 3 * padRow;
    if (only && action != only) continue;
    const uint16_t color = action == 0 ? 0xb965 : mode == LOCAL && action == moving ? accent : 0x21aa;
    d.fillRoundRect(x + 2, y, cellWidth - 5, padRow - 4, 6, color);
    textAt(x + cellWidth / 2, y + 16, acts[action], color == accent ? navy : 0xffff);
  }
}
void base() {
  auto& d = M5.Display;
  d.fillScreen(navy);
  d.setTextSize(2);
  if (setupMode) {
    textAt(160, 16, "TinyRover / SETUP", accent);
    textAt(160, 54, device);
    d.setFont(&fonts::efontCN_16);
    d.setTextSize(1);
    textAt(160, 90, "等待 Deck 配对", accent);
    d.setFont(&fonts::Font0);
    d.setTextSize(2);
    textAt(160, 135, "http://192.168.4.1");
    textAt(160, 160, pass, 0xff86);
    textAt(160, 205, "Outputs locked");
    return;
  }
  drawControls(LOCK, 0);
}
constexpr int pairButtonY = 159, pairButtonHeight = 62;
void drawPairPrompt(uint32_t prompt) {
  auto& d = M5.Display;
  d.fillScreen(navy);
  d.setFont(&fonts::efontCN_16);
  d.setTextSize(1);
  textAt(160, 24, "核对两块屏幕上的数字", accent);
  d.setFont(&fonts::Font0);
  d.setTextSize(5);
  char number[7];
  snprintf(number, sizeof number, "%06u", unsigned((prompt >> 2) & 0xfffff));
  textAt(160, 76, number);
  d.fillRoundRect(12, pairButtonY, 139, pairButtonHeight, 8, accent);
  d.fillRoundRect(169, pairButtonY, 139, pairButtonHeight, 8, 0x21aa);
  d.setFont(&fonts::efontCN_16);
  d.setTextSize(2);
  textAt(81, pairButtonY + 15, "确认", navy);
  textAt(238, pairButtonY + 15, "取消");
  d.setFont(&fonts::Font0);
}
void pairPanel() {
  static uint32_t shown = 0;
  static bool released = false;
  const uint32_t prompt = pairPrompt.load();
  if ((prompt & pairAnswerMask) != pairPending) {
    if (shown) base();
    shown = 0;
    return;
  }
  if (shown != prompt) {
    shown = prompt;
    released = false;
    drawPairPrompt(prompt);
  }
  m5gfx::touch_point_t touch[2];
  const int count = M5.Display.getTouch(touch, 2);
  if (count == 0) {
    released = true;
    return;
  }
  if (!released) return;
  released = false;
  if (count != 1 || touch[0].y < pairButtonY || touch[0].y >= pairButtonY + pairButtonHeight)
    return;
  const int x = touch[0].x;
  const PairAnswer answer = x >= 12 && x < 151 ? pairAccepted :
                            x >= 169 && x < 308 ? pairRejected : pairPending;
  if (answer != pairPending) {
    uint32_t expected = prompt;
    pairPrompt.compare_exchange_strong(expected, (prompt & ~pairAnswerMask) | answer);
  }
}
void updateUI(int row = -1) {
  Gate g;
  Data d;
  bool charging;
#ifdef TINYROVER_BODY_CALIBRATION
  bool onCalibrationPage;
#endif
  {
    Guard l;
    g = gate;
    d = dataNow;
    charging = panelPower.charging == 1;
#ifdef TINYROVER_BODY_CALIBRATION
    onCalibrationPage = calibrationPage;
#endif
  }
  auto& lcd = M5.Display;
  char b[50];
  if (row < 0 || row == 0) {
    lcd.fillRect(0, 0, 320, 22, navy);
    snprintf(b, sizeof b, "%s %s %s", cam ? "CAM" : "NO CAM", g.linked ? "LINK" : "OFF",
             names[g.mode]);
#ifdef TINYROVER_VOICE
    if (waitingForIP) snprintf(b, sizeof b, "WI-FI OFF / LOCK");
#endif
    drawStatusLine(lcd, d.bat, d.mV, b, g.linked ? accent : 0xff86, charging);
#ifdef TINYROVER_BODY_CALIBRATION
    if (!bench) textAt(285, 4, onCalibrationPage ? "BACK" : "CAL", accent);
#endif
#ifdef TINYROVER_VOICE
    voice::drawMark(lcd, voice::mark.load());
#endif
  }
  if (row < 0 || row == 1) {
    lcd.fillRect(0, 22, 320, 20, navy);
#ifdef TINYROVER_BODY_CALIBRATION
    if (onCalibrationPage) {
      const char* phase = bodyCalibration.active() ? "RUN" :
          bodyCalibration.phase() == BodyCalibration::Phase::Finished ? "DONE" :
          bodyCalibration.phase() == BodyCalibration::Phase::Aborted ? "ABORT" : "HOLD F/B";
      const unsigned pulse = BodyModel::pulseMs(bodyCalibration.bin());
      snprintf(b, sizeof b, "CAL %s %u ms  %s", phase, pulse, bodyStorage);
      textAt(160, 24, b);
    } else
#endif
    {
#ifdef TINYROVER_VOICE
      if (!bench && !g.moving && g.mode != ROAM) {
        if (voice::notice.visible(msNow())) {
          lcd.fillRect(0, 22, 320, 20, 0x07e0);  // bright green, separate from the red send mark
          textAt(160, 24, "JARVIS HEARD YOU!", navy);
        } else {
          textAt(160, 24, voice::statusLine(), accent);
        }
      } else
#endif
      textAt(160, 24, "BENCH / hold direction");
    }
  }
  if (row < 0 || row == 2) {
    lcd.fillRect(0, 42, 320, 20, navy);
    uint32_t t = msNow();
    snprintf(b, sizeof b, "F %d  B %d  US %d", d.front.fresh(t) ? d.front.mm : -1,
             d.rear.fresh(t) ? d.rear.mm : -1, d.sonar.fresh(t, 350) ? d.sonar.mm : -1);
    textAt(160, 44, b);
  }
  if (row < 0 || row == 3) {
    lcd.fillRect(0, 62, 320, 24, navy);
    const bool imuReady = d.ok && msNow() - d.imuAt < 120;
#ifdef TINYROVER_BODY_CALIBRATION
    if (onCalibrationPage) {
      uint64_t forward = 0, reverse = 0;
      for (unsigned bin = 0; bin < BodyModel::binCount; ++bin) {
        forward += bodyModel.stats(1, bin)->moved;
        reverse += bodyModel.stats(2, bin)->moved;
      }
      snprintf(b, sizeof b, "IMU %s  F:%llu B:%llu", imuReady ? "OK" : "WAIT",
               (unsigned long long)forward, (unsigned long long)reverse);
    } else
#endif
    {
      snprintf(b, sizeof b, "IMU %s  %s %s", imuReady ? "OK" : "WAIT", acts[g.moving], g.why);
    }
    textAt(160, 64, b, 0xff86);
  }

}
// Standby. The motor pins stay driven low and the cutoff task keeps running.
void rest(bool wanted) {
  static uint32_t clockMHz = getCpuFrequencyMhz();
  if (wanted == resting.load()) return;
  if (!wanted) {
    setCpuFrequencyMhz(clockMHz);
    esp_wifi_set_ps(WIFI_PS_NONE);
    resting.store(false);
    return;
  }
  {
    Guard l;
    if (otaLocked.load()) return;       // an update has just begun: panel() wakes up next
    gate.stop(msNow(), "standby");
    resting.store(true);
    outputs();
  }
  esp_wifi_set_ps(WIFI_PS_MIN_MODEM);   // stays connected, listens at every beacon
  setCpuFrequencyMhz(80);
}
void boot() {
  for (int p : pins) {
    pinMode(p, OUTPUT);
    digitalWrite(p, LOW);
  }
#ifdef TINYROVER_OTA_VERSION
  trUpdate::bootCheck();
#endif
#ifdef TINYROVER_HOST_OVERRIDE
  hostSwitch::begin(TINYROVER_HOST_OVERRIDE);
#else
  hostSwitch::begin(loadConfig(home) ? home.ip : "");
#endif
#ifdef TINYROVER_OTA_VERSION
  loadCrashSummary();
#endif
  auto cfg = M5.config();
  cfg.output_power = true;
  M5.begin(cfg);
  for (int p : pins) {
    pinMode(p, OUTPUT);
    digitalWrite(p, LOW);
  }
#ifdef TINYROVER_BODY_CALIBRATION
  bodyModel.enable(1, BodyModel::Axis::Distance, 1);
  bodyModel.enable(2, BodyModel::Axis::Distance, -1);
  if (BodyModelStore::load(bodyModel, bodyProfile)) bodyStorage = "LOADED";
#endif
  auto& lcd = M5.Display;
  if (lcd.width() < lcd.height()) lcd.setRotation(1);
  lcd.setBrightness(140);
  lcd.setTextSize(2);
  lcd.fillScreen(navy);
  textAt(160, 36, "TinyRover Direct Bench", accent);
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
  if (!otaLocked.load() && offline >= 35 && touches < 35) {
    bench = true;
    base();
    return;
  }
  textAt(160, 144, "Connecting...");
  if (!startHomeConnection(!otaLocked.load() && touches >= 35)) {
    base();
    return;
  }
  constexpr uint32_t retryInterval = 18000;
  uint32_t attemptAt = msNow();
  uint32_t touchedAt = attemptAt;
  int setupHold = 0;
  while (!WiFi.isConnected()) {
    M5.update();
    const bool top = M5.Touch.getCount() && M5.Touch.getDetail().y < 120;
    setupHold = top ? setupHold + 1 : 0;
    if (!otaLocked.load() && setupHold >= 10) {
      setupNetwork();
      base();
      return;
    }
    const uint32_t now = msNow();
#ifdef TINYROVER_VOICE
    if (voice::offlineBoot(now - attemptAt, otaLocked.load(), setupHold)) {
      waitingForIP = true;
      lcd.setBrightness(140);
      break;                        // LinkRecovery continues association in the background
    }
#endif
    sampleBattery(now);
    if (M5.Touch.getCount()) touchedAt = now;
    lcd.setBrightness(now - touchedAt < 60000 ? 140 : 0);   // no Wi-Fi: keep trying in the dark
    if (now - attemptAt >= retryInterval) {
      attemptAt = now;
      lcd.fillScreen(navy);
      textAt(160, 90, "Wi-Fi retrying");
      textAt(160, 144, "Hold TOP: setup");
      WiFi.reconnect();
    }
    delay(100);
  }
  WiFi.setSleep(false);
  WiFi.onEvent([](WiFiEvent_t e, WiFiEventInfo_t info) {
    if (e == ARDUINO_EVENT_WIFI_STA_DISCONNECTED || e == ARDUINO_EVENT_WIFI_STA_LOST_IP) {
      {
        Guard l;
        socketState.wifiLost = true;
        current.store(0);
        if (e == ARDUINO_EVENT_WIFI_STA_DISCONNECTED)
          recordLinkEvent(wifiDisconnected, info.wifi_sta_disconnected.reason);
        else
          recordLinkEvent(wifiLostIp);
      }
      haltLink("wifi_lost");
    } else if (e == ARDUINO_EVENT_WIFI_STA_GOT_IP) {
      Guard l;
      recordLinkEvent(wifiGotIp);
    }
  });
  lcd.fillScreen(navy);
  textAt(160, 181, "Starting sensors");
  cam = cameraStart();
  startLight();
  sensorBus = xSemaphoreCreateMutex();
  if (!sensorBus || xTaskCreatePinnedToCore(inertialLoop, "imu", 4096, nullptr, 5, nullptr, 1) != pdPASS) {
    haltLink("imu_task_failed");
    if (otaLocked.load()) ESP.restart();
    for (;;) delay(1000);
  }
  xTaskCreatePinnedToCore(ranges, "range", 6144, nullptr, 3, nullptr, 0);
  // The network sender owns further retries, including a cold start without Wi-Fi.
  WiFi.setAutoReconnect(false);
  if (!linkStart()) haltLink("link_error");
#ifdef TINYROVER_OTA_VERSION
  if (xTaskCreatePinnedToCore(trUpdate::server,"ota",14336,nullptr,1,nullptr,1)!=pdPASS &&
      trUpdate::trial.load()) ESP.restart();
#endif
  base();
}
void panel() {
  static PanelIdle idle;
  static Standby standby;
  static bool updating=false;
#ifdef TINYROVER_VOICE
  static int microphone = voice::off;      // as drawn on the locked screen
#endif
  if (otaLocked.load()) {
    if (!updating) {
      standby = Standby{};
      rest(false);
      idle = PanelIdle{};
      M5.Display.setBrightness(140);
      { Guard l; panelPower.backlight = 1; }
      M5.Display.fillScreen(navy);
      textAt(160,120,hostSwitch::trial.load() || hostSwitch::wanted.load() ? "New computer - locked" : "Updating - locked");
#ifdef TINYROVER_VOICE
      microphone = voice::off;
#endif
      updating=true;
    }
#ifdef TINYROVER_VOICE
    // Voice leaves an open microphone as it is until the restart; then this screen must say so too.
    const int heard = voice::mark.load();
    if (heard != microphone) {
      M5.Display.fillRect(240, 0, 20, 22, navy);
      voice::drawMark(M5.Display, heard);
      microphone = heard;
    }
#endif
    delay(10);
    return;
  }
  if (updating) { updating=false; base(); }
  if (setupMode) {
    pairPanel();
    web.handleClient();
    const uint32_t savedAt = rebootAt.load();
    if (savedAt && msNow() - savedAt >= 1600) ESP.restart();
    delay(4);
    return;
  }
  // Without its sender the car is lost to every computer. abort() needs no working Wi-Fi, leaves a
  // crash record, and after it voice stays off until a normal start.
  bool driving, stuck;
  {
    Guard l;                               // decided and locked in one go: no command can start a motor in between
    const uint32_t now = msNow();
    driving = gate.moving != 0 || gate.mode == ROAM;
    stuck = !otaLocked.load() && senderStuck(now, senderAt.load(), driving);
    if (stuck) {
      gate.stop(now, "sender");
      otaLocked.store(true);               // outputs() can now only switch off
      outputs();
    }
  }
  if (stuck) abort();
#ifdef TINYROVER_VOICE
  // The trial can take a minute. Do not take its memory, nor start a
  // microphone on the bench, setup page or locked update screen.
  static bool voiceStarted = false;
  if (!bench && !voiceStarted && !otaLocked.load()) {
    voiceStarted = true;
    voice::start();
  }
  if (waitingForIP && WiFi.isConnected()) waitingForIP = false;
#endif
  static uint32_t measuredAt = 0;
  if (!driving && msNow() - measuredAt >= 2000) {
    measuredAt = msNow();
    ramBlock.store(heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL | MALLOC_CAP_DMA));
  }
  static bool held = true;
  static int highlighted = 0;
  static const UBaseType_t normalPriority = uxTaskPriorityGet(nullptr);
  int local = 0;
  static LocalPad pad;
  static uint32_t display = 0;
  delay(8);
  if (!bench) xSemaphoreTake(sensorBus, portMAX_DELAY);
  m5gfx::touch_point_t touch[2];
  const int count = M5.Display.getTouch(touch, 2);
  const int x = count == 1 ? touch[0].x : -1, y = count == 1 ? touch[0].y : -1;
  const int action = padAction(x, y);
  bool moving, stepped;
  static uint32_t lastNumber = 0;
  {
    Guard l;
    moving = gate.moving != 0;
    stepped = gate.number != lastNumber;   // a step can begin and end between two passes
    lastNumber = gate.number;
  }
  const bool wasDark = idle.dark;
  int wanted;
  bool busy = count != 0 || moving || stepped, talking = false;
#ifdef TINYROVER_VOICE
  talking = voice::notice.visible(msNow()) || voice::busy();
  busy = busy || talking;
#endif
  {
    Guard l;
    wanted = videoDemand.wanted(current.load(), msNow());
#ifdef TINYROVER_OTA_VERSION
    busy = busy || trUpdate::trial.load();   // a new version must first prove its link
#endif
  }
  rest(standby.tick(msNow(), panelPower.vbus, busy, wanted));
  idle.tick(msNow(), count != 0, moving || talking);
  // Consume the whole wake gesture, including slides. STOP remains available.
  bool newTouch = count == 1 && !held && (!idle.waking || action == 0);
#ifdef TINYROVER_VOICE
  // Before the very first IP the old firmware stayed on a locked screen.
  // Keep STOP, consume a held finger across reconnect and never arm a move.
  if (waitingForIP && action != 0) newTouch = false;
#endif
  if (!bench) xSemaphoreGive(sensorBus);
#ifdef TINYROVER_BODY_CALIBRATION
  bool leaveCalibrationPage = false;
#endif
  {
    Guard l;
    if (otaLocked.load()) return;
    const uint32_t now = msNow();
#ifdef TINYROVER_BODY_CALIBRATION
    if (!bench && newTouch && x >= 240 && y < 24) {
      leaveCalibrationPage = calibrationPage;
      if (leaveCalibrationPage) bodyCalibration.step(now, false, gate, dataNow);
      gate.stop(now, "calibration_page_changed");
      calibrationPage = true;
      pad.heldAction = 0;
    } else if (calibrationPage) {
      if (newTouch && (action == 1 || action == 2)) bodyCalibration.start(action, now, gate, dataNow);
      bodyCalibration.step(now, count == 1 && action == bodyCalibration.action(), gate, dataNow);
    } else
#endif
    {
      pad.sample(gate, dataNow, now, count, action, newTouch);
    }
    outputs();
    moving = gate.moving != 0;
    if (gate.mode == LOCAL) local = gate.moving;
  }
#ifdef TINYROVER_BODY_CALIBRATION
  // Exit only after the calibration gate is idle and any pending Flash write is complete.
  if (calibrationPage && bodyCalibration.savePending()) {
    bodyStorage = BodyModelStore::save(bodyModel, bodyProfile) ? "SAVED" : "SAVE ERR";
    bodyCalibration.saved();
  }
  if (leaveCalibrationPage) {
    Guard l;
    calibrationPage = false;
  }
#endif
  if (held != (count != 0)) {
    // Ahead of JPEG, below IMU and the independent cutoff.
    vTaskPrioritySet(nullptr, count ? 4 : normalPriority);
  }
  held = count != 0;
  // Keep release and renewal ahead of display and auxiliary I2C work.
  if (!idle.dark && highlighted != local) {
    if (highlighted) drawControls(LOCK, 0, highlighted);
    if (local) drawControls(LOCAL, local, local);
    highlighted = local;
  }
  if (!bench) xSemaphoreTake(sensorBus, portMAX_DELAY);
  sampleBattery(msNow());
  if (!bench) {
    sampleLight();
    xSemaphoreGive(sensorBus);
  }
  static unsigned nextRow = 0;
  if (!idle.dark && (wasDark || msNow() - display >= 200)) {
    display = msNow();
    // Spread status refresh across polls during a hold. Keep CAL and battery visible.
    if (pad.deferRefresh(count, moving)) updateUI(nextRow++ % 4);
    else updateUI();
  }
  if (wasDark != idle.dark) {
    M5.Display.setBrightness(idle.dark ? 0 : 140);
    Guard l;
    panelPower.backlight = !idle.dark;
  }
}
