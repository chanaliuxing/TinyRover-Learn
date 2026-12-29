#pragma once
#include "VoiceCore.h"
#include "Wake.h"

// Ears and mouth. The rover hears its name by itself (Wake.h) and only then sends sound; the host at port
// 8768 (host/voice_gateway.py) understands, thinks and speaks. The network
// task is optional. No control, range, camera or cutoff task waits for it.
// No message can move the car. Motion stops recognition and transmission;
// no codec is changed over while moving.
// Sound leaves only after the name and to a host that has proven the voice key, and is never stored.
#ifdef TINYROVER_VOICE_HOST
#define TINYROVER_VOICE_IP TINYROVER_VOICE_HOST
#else
#define TINYROVER_VOICE_IP hostSwitch::address      // the computer in use, also after a move
#endif
namespace voice {
Retry retry;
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
Notice notice;
Admission admission;                                // only the audio task
Outbox outbox;
std::atomic<uint32_t> online(0);                     // zero until a fresh authenticated welcome
std::atomic<bool> available(false), microphoneFault(false), networkLow(false);
std::atomic<bool> networkStarted(false), critical(false);
SocketAdmission startup;
VideoRecovery videoRecovery;
SocketClose videoClose, voiceClose;
VoiceEvents callbacks;
std::atomic<bool> awaitingWelcome(false), playback(false), fragmented(false);
bool networkReady = false;                      // fixed before the audio task starts
void network(void*);
int16_t* mouth = nullptr;                          // 3 playback buffers

constexpr uint32_t dma = MALLOC_CAP_INTERNAL | MALLOC_CAP_DMA;
uint32_t freeRam() { return heap_caps_get_free_size(dma); }
uint32_t largestRam() { return heap_caps_get_largest_free_block(dma); }
bool room(uint32_t required) { return canAllocate(freeRam(), largestRam(), required); }

// Only the video worker calls these. Recheck the budget after acquiring
// the allocation slot. A prior voice check may already have spent memory.
uint32_t videoWaitMs(uint32_t tag, uint32_t queued, uint64_t ageUs, bool paused) {
  return videoRecovery.poll(startup, msNow(), tag, queued, ageUs, paused,
                            freeRam, largestRam, networkStarted, networkLow);
}
void endVideo() { startup.endVideo(); }

// Latch even a brief dip noticed only by the network task. Capture owns
// the codec and will only release it when a bus change is safe.
bool networkRoom(uint32_t need = 0) {
  const auto free = freeRam();
  const auto pressureLevel = pressure(free);
  if (pressureLevel == Pressure::pauseAudio) critical.store(true);
  if (pressureLevel != Pressure::normal) networkLow.store(true);
  if (need) {
    const auto block = largestRam();
    if (block < blockToStart) fragmented.store(true);
    if (startup.videoWanted() || !canAllocate(free, block, need)) networkLow.store(true);
  }
  return !networkLow.load();
}

bool mac(const uint8_t* in, size_t n, uint8_t* out) {
  return !mbedtls_md_hmac(mbedtls_md_info_from_type(MBEDTLS_MD_SHA256), key, sizeof key, in, n, out);
}
bool openMic() {
  const auto remaining = int32_t(openUntil.load() - msNow());
  return leave.at.load() && remaining > 0 && remaining <= 15000;
}
// Ends standby when the host answers the name and keeps it away during a conversation. Nothing
// else: the motors still need a command of their own, and none comes this way.
bool busy() { const uint32_t t = talkedAt.load(); return t && msNow() - t < 30000; }

void onSocket(void* generation, esp_event_base_t, int32_t id, void* ptr) {
  VoiceEvents::Lease lease(callbacks, generation);
  if (!lease || lost.load()) return;
  if (id == WEBSOCKET_EVENT_DISCONNECTED || id == WEBSOCKET_EVENT_ERROR || id == WEBSOCKET_EVENT_CLOSED) {
    online.store(0);
    lost.store(true);
    return;
  }
  if (id != WEBSOCKET_EVENT_DATA || lost.load()) return;
  auto e = static_cast<esp_websocket_event_data_t*>(ptr);
  if (e->op_code != 2) return;
  const size_t size = inbox.add(e->data_ptr, e->data_len, e->payload_offset, e->payload_len);
  if (!size) return;
  const uint8_t* p = inbox.data;
  uint8_t digest[32], delta = 0;
  if (!mac(p + 32, size - 32, digest)) return;
  for (int j = 0; j < 32; ++j) delta |= digest[j] ^ p[j];
  if (delta || !callbacks.accepts(generation) || lost.load()) return;
  Header h;
  memcpy(&h, p + 32, sizeof h);
  const uint8_t* body = p + 32 + sizeof h;
  const size_t n = size - 32 - sizeof h;
  if (h.type == 'W') {                             // welcome: the answer to our nonce
    if (!tag.load() && h.tag && n == sizeof nonce && !memcmp(body, nonce, n)) { heard = h.seq; tag.store(h.tag); }
    return;
  }
  if (!online.load() || !h.tag || h.tag != tag.load() || h.seq <= heard) return;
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
bool writeSocket(char type, const void* body, size_t n) {
  static uint32_t seq = 0;
  Header h = {uint8_t(type), {}, ++seq, tag.load()};
  memcpy(packet + 32, &h, sizeof h);
  memcpy(packet + 32 + sizeof h, body, n);
  const int size = int(32 + sizeof h + n);
  return mac(packet + 32, size - 32, packet) &&
         esp_websocket_client_send_bin(socket, reinterpret_cast<const char*>(packet), size,
                                       pdMS_TO_TICKS(1500)) == size;
}

// Only the audio task writes. The network task owns the socket and all waits.
void post(char type, const void* body, size_t n) {
  const uint32_t id = admission.session;
  if (id && id == online.load() && !outbox.put(id, msNow(), type, body, n)) {
    online.store(0);
    lost.store(true);
  }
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
    playback.store(false);
    mark.store(off);
    xSemaphoreGive(sensorBus);
    busMs = max(busMs, msNow() - began);
    if (to == Turn::none) return true;
    delay(20);                                     // let IMU and touch have their turn
  }
  if (!takeBus()) return false;
  const uint32_t began = msNow();
  const auto check = look();
  if (!check.allowed || check.driving) { xSemaphoreGive(sensorBus); return false; }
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

// The microphone, WakeNet and speaker have one owner. This task never enters
// the WebSocket SDK and does not wait for a connection or a reconnect.
void audio(void*) {
  Turn turn;
  SoundGate sound;
  uint32_t recorded = 0, played = 0, stateAt = 0, brokenAt = 0, hushedAt = 0;
  bool broken = false, sending = false;
  tape.wipe();
  bool named = false, interrupted = false;
  Recovery recovery;
  for (;;) {
    const Now now = look();
    if (!named) {
      if (!now.allowed || now.driving) { delay(200); continue; }
      if (!room(roomToStart)) { voiceState.store(3); delay(2000); continue; }
      if (!name.start()) { voiceState.store(5); vTaskDelete(nullptr); return; }
      named = true;
    }
    const auto free = freeRam();
    const auto pressureLevel = pressure(free);
    const bool low = critical.exchange(false) || pressureLevel == Pressure::pauseAudio;
    if (pressureLevel != Pressure::normal && networkStarted.load()) networkLow.store(true);
    if (!now.allowed || low || voiceState.load() == 4) {
      available.store(false);
      online.store(0);
      lost.store(true);
      if (admission.changed(0)) tape.wipe();
      sending = false;
      leave.end();
      openUntil.store(msNow());
      recorded = 0;
      speech.drop();
      // Never change codecs while driving or in the OTA lock. Keep the
      // model loaded and stop sampling until the dialer is gone and memory
      // is stable. A pressure stop cannot be cleared by a CAL/OTA transition.
      const bool paused = low || voiceState.load() == 4;
      voiceState.store(paused ? 4 : 1);
      const bool stopped = !otaLocked.load() && !now.driving && change(turn, Turn::none);
      if (paused) {
        if (low) recovery.timing = false;
        if (recovery.ready(msNow(), stopped && !networkStarted.load(),
                           now.allowed && !low, free, largestRam())) {
          retry.finish(msNow(), false, true);
          networkLow.store(true);
          recovery.timing = false;
          voiceState.store(1);
        }
      }
      delay(100);
      continue;
    }
    const uint32_t connection = lost.load() ? 0 : online.load();
    if (admission.changed(connection)) {
      tape.wipe();
      speech.drop();
      sending = false;
      leave.end();
      openUntil.store(msNow());
      hush.store(false);
      sound = SoundGate{};
      stateAt = 0;
      interrupted = turn.device == Turn::speaker;
    }
    voiceState.store(connection ? 2 : 1);
    if (interrupted) {
      // The E (end of speech) for the old connection may never arrive.
      // Do not wait for isPlaying or send its D to a new connection.
      available.store(false);
      if (now.driving || !change(turn, Turn::none)) { delay(50); continue; }
      interrupted = false;
      recorded = 0;
      delay(Turn::echo);
      continue;
    }
    const uint32_t t = msNow();
    const auto was = turn.device;
    if (was == Turn::mic) mark.store(sending ? voice::sending : listening);
    // Driving off ends the answer, and the host must stop sending it: the air belongs to control.
    if ((now.driving || turn.drove) && (speech.ready() || (now.driving && was == Turn::speaker))) {
      speech.drop();
      if (!hushedAt || t - hushedAt >= 500) {
        hushedAt = t | 1;
        post('X', "", 0);
      }
    }
    // A callback already decoding when the connection ended cannot
    // switch an offline microphone over to the speaker.
    const auto waiting = connection && connection == online.load() ? speech.ready() : 0;
    const auto wanted = turn.want(t, true, now.driving, waiting, speech.finished(),
                                  was == Turn::speaker && M5.Speaker.isPlaying(0));
    if (wanted != was) {
      // First open or recovery, after the model has been paid for. A
      // speaker-to-mic swap releases the old driver in change().
      if (was == Turn::none && wanted == Turn::mic && !room(beforeMic)) {
        voiceState.store(4);
        available.store(false);
        delay(100);
        continue;
      }
      if (broken && t - brokenAt < 5000) { delay(50); continue; }
      if (sending) post('Q', "", 0);
      sending = false;
      broken = !change(turn, wanted);
      microphoneFault.store(broken && wanted == Turn::mic);
      available.store(!broken);
      brokenAt = t;
      recorded = 0;
      tape.wipe();
      if (broken && wanted == Turn::speaker) {     // no voice this time, but do not stay deaf
        speech.drop();
        post('X', "", 0);
      }
      if (was == Turn::speaker && !broken) {
        post('D', &played, sizeof played);
      }
      if (wanted == Turn::speaker) played = 0;
      continue;
    }
    if (!networkStarted.load() && networkReady && was == Turn::mic && !turn.drove &&
        available.load() && retry.due(msNow()) && WiFi.isConnected() && startup.tryVoice()) {
      // Success transfers the allocation slot to network(), even when
      // it runs immediately. Only the failure paths release it here.
      const auto block = largestRam();
      fragmented.store(block < blockToStart);
      if (canAllocate(freeRam(), block, beforeNetwork)) {
        networkLow.store(false);
        networkStarted.store(true);
        if (startup.videoWanted() ||
            xTaskCreatePinnedToCore(network, "voice_net", networkStack, nullptr, 1, nullptr, 0) != pdPASS) {
          retry.finish(t, false, true);
          networkLow.store(true);
          networkStarted.store(false);
          startup.endVoice();
        }
      } else {
        startup.endVoice();
        networkLow.store(true);
        retry.finish(t, false, false);
      }
    }
    if (now.driving || turn.drove) {
      if (sending) post('Q', "", 0);
      sending = false;
      if (tape.wrote) tape.wipe();
      admission.forget();
      leave.end();                                 // after a drive it wants to be called again
      openUntil.store(t);
    } else if (connection && (!stateAt || t - stateAt >= (resting.load() ? 10000 : 2000))) {
      stateAt = t;
      char state[192];
      const int n = telemetry(state, sizeof state);
      if (n > 0 && size_t(n) < sizeof state) post('T', state, n);
    }
    if (turn.device == Turn::speaker) {
      if (!connection || connection != online.load()) { delay(10); continue; }
      int16_t* buffer = mouth + (played / frameSamples % 3) * frameSamples;
      const size_t n = speech.pop(buffer, frameSamples);
      if (!n) { delay(10); continue; }
      memset(buffer + n, 0, (frameSamples - n) * 2);
      if (M5.Speaker.playRaw(buffer, frameSamples, rate, false, 1, 0)) {   // waits while two are queued
        playback.store(true);
        played += frameSamples;
      }
      talkedAt.store(t | 1);
      continue;
    }
    if (turn.device != Turn::mic) { delay(50); continue; }
    // A stale follow-up window must not reopen when the millisecond counter wraps.
    leave.expire(t);
    // Two requests are queued, so the one before the previous is complete when this returns.
    if (!M5.Mic.record(ear + (recorded % 3) * frameSamples, frameSamples)) {
      microphoneFault.store(true);
      available.store(false);
      delay(20);
      continue;
    }
    available.store(true);
    microphoneFault.store(false);
    ++recorded;
    const auto after = look();
    if (recorded < 3 || now.driving || turn.drove || !after.allowed || after.driving) continue;
    const int16_t* frame = ear + (recorded % 3) * frameSamples;
    const bool called = name.hear(frame, frameSamples);
    const auto done = look();
    if (!done.allowed || done.driving) continue;
    if (called) notice.heard(msNow());
    if (!connection || connection != online.load() || !admission.sample()) continue;
    tape.put(frame);
    if (!admission.canCall()) continue;
    const bool hushed = hush.exchange(false);
    if (hushed || (sending && leave.tooLong(t))) {
      sound.shut();
      if (sending) post('Q', "", 0);
      sending = false;
      if (!called) { tape.wipe(); continue; }
    }
    const float loud = level(frame, frameSamples);
    if (!sending) {
      sound.push(loud, false);                     // learns how loud the room is; opens nothing
      if (!admission.begin(called, openMic())) continue;         // nothing of it leaves the car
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
      if (called) post('K', start, sizeof start);
      sending = true;
    }
    const bool last = sound.push(loud, openMic()) == SoundGate::closes;
    for (uint32_t i = 0; tape.waiting() && (last || i < Tape::burst); ++i)
      post('A', tape.at(tape.sent++), frameBytes);
    if (last) {
      post('Q', "", 0);
      sending = false;
      tape.wipe();
    }
  }
}

void network(void*) {
  char url[72];
  snprintf(url, sizeof url, "ws://%s:8768/voice", TINYROVER_VOICE_IP);
  esp_websocket_client_config_t cfg = {};
  cfg.uri = url;
  cfg.buffer_size = 4352;                          // above 4096 malloc() takes PSRAM
  cfg.task_stack = sdkStack;
  cfg.task_prio = 2;                               // the SDK's 5 would equal the IMU
  cfg.disable_auto_reconnect = true;
  static uint32_t serial = 0;  // unique across short-lived network tasks
  bool talked = false;
  const Now now = look();
  if (available.load() && now.allowed && !now.driving && WiFi.isConnected() && networkRoom(beforeSocket)) {
    awaitingWelcome.store(false);
    lost.store(false);
    tag.store(0);
    outbox.clear();
    heard = 0;
    inbox.have = 0;
    esp_fill_random(nonce, sizeof nonce);
    socket = esp_websocket_client_init(&cfg);
    if (!socket) networkLow.store(true);
    if (socket) {
      const bool started = networkRoom(beforeSdkTask) && available.load() && !lost.load() &&
          esp_websocket_register_events(socket, WEBSOCKET_EVENT_ANY, onSocket, callbacks.begin()) == ESP_OK &&
          !startup.videoWanted() && esp_websocket_client_start(socket) == ESP_OK;
      startup.endVoice();
      if (started) {
        const uint32_t start = msNow();
        bool greeted = false;
        while (networkRoom() && available.load() && !lost.load() && !tag.load() && msNow() - start < 5000) {
          if (!greeted && esp_websocket_client_is_connected(socket)) {
            greeted = true;
            if (!writeSocket('H', nonce, sizeof nonce)) break;
            awaitingWelcome.store(true);
          }
          delay(20);
        }
        if (networkRoom() && tag.load() && !lost.load() && available.load()) {
          if (!++serial) ++serial;
          awaitingWelcome.store(false);
          online.store(serial);
          while (available.load() && !lost.load() && online.load() == serial && WiFi.isConnected()) {
            if (!networkRoom()) break;
            const auto check = look();
            if (!check.allowed || check.driving) break;
            auto p = outbox.first();
            if (!p) { delay(5); continue; }
            if (!p->current(serial, msNow()) || !writeSocket(p->type, p->body, p->size)) break;
            talked = true;
            outbox.pop();
          }
        }
      }
      // Revoke first. Admitted callbacks can still finish their writes.
      // Drain outside locks before clearing the old session or reusing it.
      callbacks.retire(lost, voiceClose, msNow, []() { delay(1); });
      online.store(0);
      tag.store(0);
      heard = 0;
      inbox.have = 0;
      speech.cancel(); // producer cut only, never move the audio reader's tail
      leave.end();
      openUntil.store(msNow());
      hush.store(false);
      talkedAt.store(0);
      outbox.clear();
      // SDK stop can return early. Preserve the existing settling delay;
      // the lease protects application state, not SDK task lifetime.
      voiceClose.run(started, msNow, []() { esp_websocket_client_stop(socket); },
                     []() { delay(200); }, []() { esp_websocket_client_destroy(socket); });
      socket = nullptr;
    } else startup.endVoice();
  } else startup.endVoice();
  networkRoom();
  retry.finish(msNow(), talked, networkLow.load());
  networkStarted.store(false);
  vTaskDelete(nullptr);  // free this stack too; no task sleeps through backoff
}
void start() {
  // An update is confirmed before voice first runs, so the bootloader would not undo a crash
  // in here. After any crash the car stays mute until a normal restart, and can be updated.
  const auto why = esp_reset_reason();
  if (why != ESP_RST_POWERON && why != ESP_RST_SW && why != ESP_RST_EXT && why != ESP_RST_DEEPSLEEP) return;
  constexpr uint32_t samples = 1 << 17;            // 8 s of speech, in PSRAM
  ear = static_cast<int16_t*>(ps_malloc(3 * frameBytes));
  tape.data = static_cast<int16_t*>(ps_malloc(Tape::frames * frameBytes));
  if (!ear || !tape.data) { voiceState.store(3); return; }
  speech.data = static_cast<int16_t*>(ps_malloc(samples * 2));
  speech.size = samples;
  packet = static_cast<uint8_t*>(ps_malloc(Inbox::room));
  inbox.data = static_cast<uint8_t*>(ps_malloc(Inbox::room));
  mouth = static_cast<int16_t*>(ps_malloc(3 * frameBytes));
  outbox.pieces = static_cast<Outbox::Piece*>(ps_calloc(Outbox::slots, sizeof(Outbox::Piece)));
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
  networkReady = outbox.pieces && speech.data && packet && inbox.data && mouth &&
      ::mac(reinterpret_cast<const uint8_t*>("rover-voice-v1"), 14, key);
  if (xTaskCreatePinnedToCore(audio, "voice", 6144, nullptr, 1, nullptr, 0) != pdPASS) {
    voiceState.store(3);
    return;
  }
}

// The display polls these atomics independently of both workers. Keep
// the regular status visible on alternate turns. Never wake the panel.
const char* slowOperation() {
  const auto turn = msNow() / 2000;
  if (!(turn & 1)) return nullptr;
  const char* lines[3];
  unsigned count = 0;
  const auto audio = voiceClose.overdue(msNow), image = videoClose.overdue(msNow);
  if (audio != SocketClose::idle)
    lines[count++] = audio == SocketClose::draining ? "VOICE CALLBACK SLOW" :
                     audio == SocketClose::stopping ? "VOICE STOP SLOW" : "VOICE DESTROY SLOW";
  if (image != SocketClose::idle)
    lines[count++] = image == SocketClose::stopping ? "VIDEO STOP SLOW" : "VIDEO DESTROY SLOW";
  const auto ram = videoRecovery.fault.load();
  if (ram != VideoRecovery::clear)
    lines[count++] = ram == VideoRecovery::both ? "VIDEO RAM + BLOCK" :
                     ram == VideoRecovery::total ? "VIDEO LOW RAM" : "VIDEO RAM BLOCK";
  return count ? lines[(turn / 2) % count] : nullptr;
}

// Only the display task draws. Normal state, RAM and model failures remain
// distinguishable even if no station is receiving the signed telemetry.
const char* statusLine() {
  if (const char* note = slowOperation()) return note;
  const int state = voiceState.load();
  if (state == 0) return "JARVIS: OFF";
  if (state == 3) return "JARVIS: START RAM";
  if (state == 4) return "JARVIS: RAM STOP";
  if (state == 5) return "JARVIS: MODEL ERROR";
  if (microphoneFault.load()) return "JARVIS: MIC ERROR";
  if (!available.load()) return "JARVIS: STARTING";
  if (state == 2) return playback.load() ? "JARVIS: PLAYBACK" : "JARVIS: ONLINE";
  if (!networkReady) return "JARVIS: LOCAL / NO NET";
  if (networkLow.load()) return fragmented.load() ? "JARVIS: LOCAL / RAM BLOCK" : "JARVIS: LOCAL / NET RAM";
  if (awaitingWelcome.load()) return "JARVIS: LOCAL / NO AUTH";
  return "JARVIS: LOCAL / NO LINK";
}
}
