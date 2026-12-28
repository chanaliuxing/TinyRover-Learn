#pragma once
#include "VoiceCore.h"
#include "Wake.h"

// Ears and mouth. The rover hears its name by itself (Wake.h) and only then sends sound; the host at port
// 8768 (host/voice_gateway.py) understands, thinks and speaks. An own socket and an own task below control, ranges and pictures:
// whatever fails here, nothing in Link.h, Gate.h or the cutoff waits for it. No message on this
// socket can move the car. While the car drives no sound is sent or played and
// no codec is changed over; only tiny "stopped" notes (Q, X) leave.
// Sound leaves only after the name and to a host that has proven the voice key, and is never stored.
#ifdef TINYROVER_VOICE_HOST
#define TINYROVER_VOICE_IP TINYROVER_VOICE_HOST
#else
#define TINYROVER_VOICE_IP hostSwitch::address      // the computer in use, also after a move
#endif
namespace voice {
constexpr uint32_t retryMin = 5000, retryAgain = 1000, retryMax = 60000;
esp_websocket_client_handle_t socket = nullptr;
std::atomic<uint64_t> tag(0);                      // 0: the host has proven nothing yet
std::atomic<bool> lost(false);
std::atomic<uint32_t> openUntil(0), talkedAt(0);
std::atomic<int> mark(off);                         // for the screen: what the microphone does
std::atomic<bool> hush(false);                     // the host has the question, or wants none
Leave leave;
uint8_t nonce[16], key[32];                        // key: for this link only, derived from the pairing key
uint32_t heard = 0;                                // socket task only, reset without a socket
Speech speech;
Inbox inbox;
uint8_t* packet = nullptr;
int16_t* ear = nullptr;                            // 3 capture buffers
Tape tape;
Name name;
int16_t* mouth = nullptr;                          // 3 playback buffers

// Wi-Fi takes internal memory for every packet it sends or receives. Voice must never use up the
// last of it, or control and pictures stop as well: it does not start, or leaves until the next start.
bool enoughMemory(bool running) {
  constexpr uint32_t kind = MALLOC_CAP_INTERNAL | MALLOC_CAP_DMA;
  return roomFor(heap_caps_get_free_size(kind), running ? 0 : heap_caps_get_largest_free_block(kind), running);
}

bool mac(const uint8_t* in, size_t n, uint8_t* out) {
  return !mbedtls_md_hmac(mbedtls_md_info_from_type(MBEDTLS_MD_SHA256), key, sizeof key, in, n, out);
}
bool openMic() { return int32_t(openUntil.load() - msNow()) > 0; }
// Ends standby when the host answers the name and keeps it away during a conversation. Nothing
// else: the motors still need a command of their own, and none comes this way.
bool busy() { const uint32_t t = talkedAt.load(); return t && msNow() - t < 30000; }

void onSocket(void*, esp_event_base_t, int32_t id, void* ptr) {
  if (id == WEBSOCKET_EVENT_DISCONNECTED || id == WEBSOCKET_EVENT_ERROR || id == WEBSOCKET_EVENT_CLOSED) {
    lost.store(true);
    return;
  }
  if (id != WEBSOCKET_EVENT_DATA) return;
  auto e = static_cast<esp_websocket_event_data_t*>(ptr);
  if (e->op_code != 2) return;
  const size_t size = inbox.add(e->data_ptr, e->data_len, e->payload_offset, e->payload_len);
  if (!size) return;
  const uint8_t* p = inbox.data;
  uint8_t digest[32], delta = 0;
  if (!mac(p + 32, size - 32, digest)) return;
  for (int j = 0; j < 32; ++j) delta |= digest[j] ^ p[j];
  if (delta) return;
  Header h;
  memcpy(&h, p + 32, sizeof h);
  const uint8_t* body = p + 32 + sizeof h;
  const size_t n = size - 32 - sizeof h;
  if (h.type == 'W') {                             // welcome: the answer to our nonce
    if (!tag.load() && h.tag && n == sizeof nonce && !memcmp(body, nonce, n)) { heard = h.seq; tag.store(h.tag); }
    return;
  }
  if (!h.tag || h.tag != tag.load() || h.seq <= heard) return;
  heard = h.seq;
  if (h.type != 'M' || (n == 2 && (body[0] | body[1]))) talkedAt.store(msNow() | 1);      // a no wakes nothing
  if (h.type == 'P' && n && !(n & 1)) speech.push(body, n / 2);    // full: that piece is lost
  else if (h.type == 'E') speech.finish();
  else if (h.type == 'X') speech.cancel();
  else if (h.type == 'M' && n == 2) {              // send even quiet sound for a while; 0: no more, until the name
    const uint32_t ms = body[0] | body[1] << 8;
    if (!ms) { openUntil.store(msNow()); hush.store(true); }
    else if (leave.ask(msNow())) { hush.store(false); openUntil.store(msNow() + (ms < 15000 ? ms : 15000)); }
  }
}
bool send(char type, const void* body, size_t n) {
  static uint32_t seq = 0;
  Header h = {uint8_t(type), {}, ++seq, tag.load()};
  memcpy(packet + 32, &h, sizeof h);
  memcpy(packet + 32 + sizeof h, body, n);
  const int size = int(32 + sizeof h + n);
  return mac(packet + 32, size - 32, packet) &&
         esp_websocket_client_send_bin(socket, reinterpret_cast<const char*>(packet), size,
                                       pdMS_TO_TICKS(1500)) == size;
}

struct Now { bool allowed, driving; };
Now look() {
  Guard l;
  bool allowed = !otaLocked.load();                // standby too: the name must be heard at any time
#ifdef TINYROVER_BODY_CALIBRATION
  allowed = allowed && !calibrationPage;
#endif
  return {allowed, gate.moving != 0 || gate.mode == ROAM};
}
// The internal bus carries touch, IMU, light, power and both codecs. Held only for the change
// over, and not at all while the car drives or an update shuts the camera down: every way to a
// codec comes through here, also the one after a lost connection.
uint32_t busMs = 0;                                // the longest a change over has held the bus
bool takeBus() {
  if (otaLocked.load() || look().driving) return false;
  if (xSemaphoreTake(sensorBus, pdMS_TO_TICKS(200)) != pdTRUE) return false;
  if (!otaLocked.load() && !look().driving) return true;    // it may have driven off while we waited
  xSemaphoreGive(sensorBus);
  return false;
}
bool change(Turn& turn, Turn::Device to) {
  if (turn.device == to) return true;
  if (turn.device != Turn::none) {
    if (!takeBus()) return false;
    const uint32_t began = msNow();
    if (turn.device == Turn::mic) M5.Mic.end();
    else M5.Speaker.end();
    turn.device = Turn::none;
    mark.store(off);
    xSemaphoreGive(sensorBus);
    busMs = max(busMs, msNow() - began);
    if (to == Turn::none) return true;
    delay(20);                                     // let IMU and touch have their turn
  }
  if (!takeBus()) return false;
  const uint32_t began = msNow();
  const bool ok = to == Turn::mic ? M5.Mic.begin() : M5.Speaker.begin();
  xSemaphoreGive(sensorBus);
  busMs = max(busMs, msNow() - began);
  if (ok) turn.device = to;
  if (turn.device == Turn::mic) mark.store(listening);
  return ok;
}
int telemetry(char* out, size_t room) {
  Data d;
  PanelPower power;
  { Guard l; d = dataNow; power = panelPower; }
  const uint32_t t = msNow();
  return snprintf(out, room, "{\"battery\":%d,\"mv\":%d,\"charging\":%d,\"front\":%d,\"rear\":%d,"
                  "\"ram\":%u,\"ram_min\":%u,\"bus_ms\":%u}",
                  d.bat, d.mV, power.charging, d.front.fresh(t) ? d.front.mm : -1,
                  d.rear.fresh(t) ? d.rear.mm : -1,
                  unsigned(heap_caps_get_free_size(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT)),
                  unsigned(heap_caps_get_minimum_free_size(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT)), unsigned(busMs));
}

// One connection, from the welcome to the first trouble.
void converse(Turn& turn) {
  SoundGate sound;
  uint32_t recorded = 0, played = 0, stateAt = 0, brokenAt = 0, hushedAt = 0;
  bool broken = false, sending = false;
  tape.wipe();
  for (;;) {
    const Now now = look();
    if (lost.load() || !now.allowed || !WiFi.isConnected()) return;
    if (!enoughMemory(true)) { voiceState.store(4); return; }      // for good, see worker()
    const uint32_t t = msNow();
    const auto was = turn.device;
    if (was == Turn::mic) mark.store(sending ? voice::sending : listening);
    // Driving off ends the answer, and the host must stop sending it: the air belongs to control.
    if ((now.driving || turn.drove) && (speech.ready() || (now.driving && was == Turn::speaker))) {
      speech.drop();
      if (!hushedAt || t - hushedAt >= 500) {
        hushedAt = t | 1;
        if (!send('X', "", 0)) return;
      }
    }
    const auto wanted = turn.want(t, true, now.driving, speech.ready(), speech.finished(),
                                  was == Turn::speaker && M5.Speaker.isPlaying(0));
    if (wanted != was) {
      if (broken && t - brokenAt < 5000) { delay(50); continue; }
      if (sending && !send('Q', "", 0)) return;
      sending = false;
      broken = !change(turn, wanted);
      brokenAt = t;
      recorded = 0;
      tape.wipe();
      if (broken && wanted == Turn::speaker) {     // no voice this time, but do not stay deaf
        speech.drop();
        if (!send('X', "", 0)) return;
      }
      if (was == Turn::speaker && !broken) {
        if (!send('D', &played, sizeof played)) return;
      }
      if (wanted == Turn::speaker) played = 0;
      continue;
    }
    if (now.driving) {
      if (sending && !send('Q', "", 0)) return;
      sending = false;
      if (tape.wrote) tape.wipe();
      leave.end();                                 // after a drive it wants to be called again
      openUntil.store(t);
    } else if (t - stateAt >= (resting.load() ? 10000 : 2000)) {
      stateAt = t;
      char state[192];
      const int n = telemetry(state, sizeof state);
      if (!send('T', state, n)) return;
    }
    if (turn.device == Turn::speaker) {
      int16_t* buffer = mouth + (played / frameSamples % 3) * frameSamples;
      const size_t n = speech.pop(buffer, frameSamples);
      if (!n) { delay(10); continue; }
      memset(buffer + n, 0, (frameSamples - n) * 2);
      if (M5.Speaker.playRaw(buffer, frameSamples, rate, false, 1, 0))     // waits while two are queued
        played += frameSamples;
      talkedAt.store(t | 1);
      continue;
    }
    if (turn.device != Turn::mic) { delay(50); continue; }
    // Two requests are queued, so the one before the previous is complete when this returns.
    if (!M5.Mic.record(ear + (recorded % 3) * frameSamples, frameSamples)) { delay(20); continue; }
    if (++recorded < 3 || now.driving) continue;
    const int16_t* frame = ear + (recorded % 3) * frameSamples;
    tape.put(frame);
    const bool called = name.hear(frame, frameSamples);      // always, so that an old call is out of its memory
    const bool hushed = hush.exchange(false);
    if (hushed || (sending && leave.tooLong(t))) {
      sound.shut();
      if (sending && !send('Q', "", 0)) return;
      sending = false;
      if (!called) { tape.wipe(); continue; }
    }
    const float loud = level(frame, frameSamples);
    if (!sending) {
      sound.push(loud, false);                     // learns how loud the room is; opens nothing
      if (!called && !openMic()) continue;         // nothing of it leaves the car
      uint16_t start[2] = {0, uint16_t(sound.noise < 65535 ? sound.noise : 65535)};
      if (called) {
        openUntil.store(t + 6000);                 // the host's M follows within 2 s, or it says no
        leave.call(t);
        start[0] = uint16_t(tape.rewind());
      } else {
        tape.skip();                               // more was asked after an answer: from this frame on
        --tape.sent;
      }
      mark.store(voice::sending);                  // before the first of it leaves
      if (called && !send('K', start, sizeof start)) return;
      sending = true;
    }
    const bool last = sound.push(loud, openMic()) == SoundGate::closes;
    for (uint32_t i = 0; tape.waiting() && (last || i < Tape::burst); ++i)
      if (!send('A', tape.at(tape.sent++), frameBytes)) return;
    if (last) {
      if (!send('Q', "", 0)) return;
      sending = false;
      tape.wipe();
    }
  }
}

void worker(void*) {
  char url[72];
  snprintf(url, sizeof url, "ws://%s:8768/voice", TINYROVER_VOICE_IP);
  esp_websocket_client_config_t cfg = {};
  cfg.uri = url;
  cfg.buffer_size = 4352;                          // above 4096 malloc() takes PSRAM
  cfg.task_stack = 6144;
  cfg.task_prio = 2;                               // the SDK's 5 would equal the IMU
  cfg.disable_auto_reconnect = true;
  voiceState.store(1);
  Turn turn;
  uint32_t wait = retryMin;
  bool named = false;
  for (;;) {
    const Now now = look();
    if (!now.allowed || now.driving || !WiFi.isConnected()) { delay(200); continue; }
    if (!enoughMemory(false)) { voiceState.store(3); delay(5000); continue; }
    if (!named) {                                  // the model first: what is left must still do for Wi-Fi
      named = name.start();
      if (named) continue;
      voiceState.store(5);
      vTaskDelete(nullptr);
    }
    lost.store(false);
    tag.store(0);
    openUntil.store(msNow());
    hush.store(false);
    leave.end();
    speech.reset();
    heard = 0;
    esp_fill_random(nonce, sizeof nonce);
    bool talked = false;
    socket = esp_websocket_client_init(&cfg);
    if (socket) {
      if (esp_websocket_register_events(socket, WEBSOCKET_EVENT_ANY, onSocket, nullptr) == ESP_OK &&
          esp_websocket_client_start(socket) == ESP_OK) {
        const uint32_t start = msNow();
        bool greeted = false;
        while (!lost.load() && !tag.load() && msNow() - start < 5000) {
          if (!greeted && esp_websocket_client_is_connected(socket)) {
            greeted = true;
            if (!send('H', nonce, sizeof nonce)) break;
          }
          delay(20);
        }
        talked = tag.load() != 0;
        if (talked) { voiceState.store(2); converse(turn); tape.wipe(); }
        if (turn.device == Turn::mic) mark.store(listening);     // until it stands and can be closed
        // Waits for the car to stand. An update never uses the bus again before its restart, nor do we.
        while (!otaLocked.load() && !change(turn, Turn::none)) delay(50);
        esp_websocket_client_stop(socket);
        delay(200);                                // its task may still be closing by itself
      }
      esp_websocket_client_destroy(socket);
      socket = nullptr;
    }
    // It has just taken more than there was, and would again: off until the next start.
    if (voiceState.load() == 4) vTaskDelete(nullptr);
    voiceState.store(1);
    if (talked) wait = retryMin;
    delay(talked ? retryAgain : wait);
    if (!talked) wait = wait * 2 < retryMax ? wait * 2 : retryMax;
  }
}
void start() {
  // An update is confirmed before voice first runs, so the bootloader would not undo a crash
  // in here. After any crash the car stays mute until a normal restart, and can be updated.
  const auto why = esp_reset_reason();
  if (why != ESP_RST_POWERON && why != ESP_RST_SW && why != ESP_RST_EXT && why != ESP_RST_DEEPSLEEP) return;
  constexpr uint32_t samples = 1 << 17;            // 8 s of speech, in PSRAM
  speech.data = static_cast<int16_t*>(ps_malloc(samples * 2));
  speech.size = samples;
  packet = static_cast<uint8_t*>(ps_malloc(Inbox::room));
  inbox.data = static_cast<uint8_t*>(ps_malloc(Inbox::room));
  ear = static_cast<int16_t*>(ps_malloc(3 * frameBytes));
  tape.data = static_cast<int16_t*>(ps_malloc(Tape::frames * frameBytes));
  mouth = static_cast<int16_t*>(ps_malloc(3 * frameBytes));
  if (!speech.data || !packet || !inbox.data || !ear || !mouth || !tape.data ||
      !::mac(reinterpret_cast<const uint8_t*>("rover-voice-v1"), 14, key)) return;      // no voice, the car is unaffected
  auto m = M5.Mic.config();
  m.sample_rate = rate;
  m.task_priority = 2;
  m.task_pinned_core = 0;
  M5.Mic.config(m);
  auto s = M5.Speaker.config();
  s.task_priority = 2;
  s.task_pinned_core = 0;
  M5.Speaker.config(s);
  M5.Speaker.setVolume(128);
  xTaskCreatePinnedToCore(worker, "voice", 6144, nullptr, 1, nullptr, 0);
}
}
