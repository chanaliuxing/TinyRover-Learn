#pragma once
#include <atomic>
#include <math.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

// Voice decisions without hardware, tested by tests/voice.cpp. Nothing here knows the motors.
namespace voice {
constexpr uint32_t rate = 16000;
constexpr size_t frameSamples = 640;               // 40 ms
constexpr size_t frameBytes = frameSamples * 2;

// Every message, both ways: HMAC-SHA256 (32) | type | 3 zero bytes | seq | tag | body.
// The host picks the tag after it has seen the rover's nonce, so nothing old can be replayed.
struct __attribute__((packed)) Header {
  uint8_t type, zero[3];
  uint32_t seq;
  uint64_t tag;
};
static_assert(sizeof(Header) == 16, "wire format");
constexpr size_t maxBody = 2048;

inline float level(const int16_t* s, size_t n) {
  if (!n) return 0;
  double sum = 0, square = 0;                      // without the DC offset
  for (size_t i = 0; i < n; ++i) { sum += s[i]; square += double(s[i]) * s[i]; }
  const double mean = sum / n;
  return float(sqrt(square / n - mean * mean > 0 ? square / n - mean * mean : 0));
}

// A quiet room sends nothing. Same rule as the Deck's wake_word.EnergyGate, at 40 ms a frame.
struct SoundGate {
  static constexpr float factor = 3, minimum = 80;
  static constexpr int hold = 38;                  // 1.5 s
  float noise = -1;
  int left = 0;
  enum Result { quiet, opens, on, closes };
  Result push(float rms, bool forced) {
    if (noise < 0) noise = rms;
    const float limit = noise * factor > minimum ? noise * factor : minimum;
    const bool was = left > 0;
    if (forced || rms > limit) {
      left = hold;
      return was ? on : opens;
    }
    if (was) return --left ? on : closes;
    noise += (rms - noise) * .02f;
    return quiet;
  }
};

// One writer (socket task), one reader (voice task), no lock. Positions only grow.
struct Speech {
  int16_t* data = nullptr;
  uint32_t size = 0;                               // samples, a power of two
  std::atomic<uint32_t> head{0}, tail{0}, cut{0}, end{0};
  void reset() { head = 0; tail = 0; cut = 0; end = 0; }
  // writer
  bool push(const uint8_t* bytes, size_t n) {
    const uint32_t h = head.load(std::memory_order_relaxed);
    if (!data || n > size - (h - tail.load(std::memory_order_acquire))) return false;
    for (size_t i = 0; i < n; ++i)
      data[(h + i) & (size - 1)] = int16_t(bytes[2 * i] | bytes[2 * i + 1] << 8);
    head.store(h + uint32_t(n), std::memory_order_release);
    return true;
  }
  void finish() { end.store(head.load()); }
  void cancel() { cut.store(head.load()); end.store(head.load()); }
  // reader
  uint32_t ready() {
    const uint32_t c = cut.load(std::memory_order_acquire), t = tail.load(std::memory_order_relaxed);
    if (int32_t(c - t) > 0) tail.store(c, std::memory_order_release);
    return head.load(std::memory_order_acquire) - tail.load(std::memory_order_relaxed);
  }
  size_t pop(int16_t* out, size_t n) {
    const uint32_t have = ready(), t = tail.load(std::memory_order_relaxed);
    if (n > have) n = have;
    for (size_t i = 0; i < n; ++i) out[i] = data[(t + i) & (size - 1)];
    tail.store(t + uint32_t(n), std::memory_order_release);
    return n;
  }
  void drop() { tail.store(head.load(std::memory_order_acquire), std::memory_order_release); }
  bool finished() const { return end.load() == head.load(); }
};

// Microphone and loudspeaker share one I2S port, so one at a time: the rover cannot hear itself.
// Changing over uses the bus of touch and IMU, hence never while the car drives.
struct Turn {
  enum Device { none, mic, speaker };
  static constexpr uint32_t prebuffer = rate * 3 / 10, settle = 500, starve = 2000, echo = 250;
  Device device = none;
  uint32_t droveAt = 0, soundAt = 0;
  bool drove = false;
  // waiting: samples received and not yet played. playing: the loudspeaker still has some.
  Device want(uint32_t now, bool allowed, bool driving, uint32_t waiting, bool finished, bool playing) {
    if (driving) { droveAt = now; drove = true; }
    if (drove && now - droveAt >= settle) drove = false;
    if (!allowed) return none;
    if (drove) return device;                      // keep what there is, touch no bus
    if (device == speaker) {
      if (waiting || playing) soundAt = now;
      const uint32_t silent = now - soundAt;
      return silent < (finished ? echo : starve) ? speaker : mic;
    }
    if (waiting && (finished || waiting >= prebuffer)) {
      soundAt = now;
      return speaker;
    }
    return mic;
  }
};
}
