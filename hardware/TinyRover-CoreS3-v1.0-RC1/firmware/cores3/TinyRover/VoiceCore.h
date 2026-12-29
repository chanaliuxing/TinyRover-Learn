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
  static constexpr int hold = 38, block = 250;     // 1.5 s, 10 s
  float noise = -1, softest = 0;
  int left = 0, frames = 0;
  void shut() { left = 0; }
  enum Result { quiet, opens, on, closes };
  Result push(float rms, bool forced) {
    if (noise < 0) noise = rms;
    const float limit = noise * factor > minimum ? noise * factor : minimum;
    const bool was = left > 0;
    // A fan that starts must not hold the gate open for good: what never got softer than this
    // for 10 s is the room. Talk has pauses.
    if (!was) frames = 0;
    softest = frames && softest < rms ? softest : rms;
    if (++frames >= block) {
      if (softest > noise) noise = softest;
      frames = 0;
    }
    if (forced || rms > limit) {
      left = hold;
      return was ? on : opens;
    }
    if (was) return --left ? on : closes;
    noise += (rms - noise) * .02f;
    return quiet;
  }
};

// The last sound the car has heard, by itself: until its name is heard none of it leaves. From then on it goes out in
// order, from a little before the name, a few frames at a time to catch up with the recording.
struct Tape {
  static constexpr uint32_t frames = 40, before = 38, burst = 3;     // 1.6 s, 1.5 s, frames sent per frame recorded
  int16_t* data = nullptr;
  uint32_t wrote = 0, sent = 0;
  int16_t* at(uint32_t i) const { return data + i % frames * frameSamples; }
  void put(const int16_t* s) { memcpy(at(wrote++), s, frameBytes); }
  uint32_t rewind() {                              // how many frames before now go out
    const uint32_t n = wrote < before ? wrote : before;
    sent = wrote - n;
    return n;
  }
  void skip() { sent = wrote; }
  uint32_t waiting() const { return wrote - sent; }
  void wipe() {
    if (data) memset(data, 0, frames * frameBytes);
    wrote = sent = 0;
  }
};

// Only ordinary configured starts can finish boot before the first Wi-Fi
// connection. Never run a model during a trial or interrupt a setup gesture.
inline bool offlineBoot(uint32_t elapsed, bool locked, int setupHold) {
  return !locked && !setupHold && elapsed >= 6000;
}

// The local wake belongs to the display, never to a connection. msNow() wraps.
struct Notice {
  std::atomic<uint32_t> until{0};
  void heard(uint32_t now) { until.store((now + 4000) | 1); }
  bool visible(uint32_t now) {
    uint32_t end = until.load();
    if (!end) return false;
    if (int32_t(end - now) > 0) return true;
    until.compare_exchange_strong(end, 0);
    return false;
  }
};

// Capture has two queued requests. After a new handshake discard those two
// completions from the network path. Only new samples enter the pre-roll.
// Never turn the tail of an offline name into a new session: wait one full
// history window. Local detection and the screen continue throughout.
struct Admission {
  uint32_t session = 0;
  unsigned fresh = 0;
  bool calledHere = false;
  void forget() { fresh = 0; calledHere = false; }
  bool changed(uint32_t incoming) {
    if (session == incoming) return false;
    session = incoming;
    forget();
    return true;
  }
  bool sample() {
    if (!session) return false;
    if (fresh < Tape::frames + 2) ++fresh;
    return fresh > 2;
  }
  bool canCall() const { return session && fresh >= Tape::frames + 2; }
  bool begin(bool heard, bool followUp) {
    if (!canCall()) return false;
    if (heard) calledHere = true;
    return heard || (calledHere && followUp);
  }
};

// Bounded single-producer (capture), single-consumer (network) handoff in PSRAM.
// A socket timeout must never hold the microphone. A stalled turn is cancelled,
// never replayed in a new session. No disconnected recording is queued.
struct Outbox {
  struct Piece {
    uint32_t session, at;
    size_t size;
    char type;
    uint8_t body[frameBytes];
    bool current(uint32_t id, uint32_t now) const {
      return id && id == session && now - at < 500;
    }
  };
  static constexpr unsigned slots = 64;  // enough for a full pre-roll, plus control messages
  Piece* pieces = nullptr;
  std::atomic<uint32_t> head{0}, tail{0};
  bool put(uint32_t session, uint32_t now, char type, const void* body, size_t size) {
    const uint32_t h = head.load();
    if (!session || !pieces || size > frameBytes || h - tail.load() >= slots) return false;
    Piece& p = pieces[h % slots];
    p.session = session;
    p.at = now;
    p.size = size;
    p.type = type;
    if (size) memcpy(p.body, body, size);
    head.store(h + 1);
    return true;
  }
  Piece* first() {
    const uint32_t t = tail.load();
    return t == head.load() ? nullptr : &pieces[t % slots];
  }
  void pop() {
    const uint32_t t = tail.load();
    memset(&pieces[t % slots], 0, sizeof(Piece));
    tail.store(t + 1);
  }
  void clear() { while (first()) pop(); }
};

// Whether the host may ask for sound without the name being called again. Every call, and every answer after
// it, is good for a while; without a call the host gets nothing, whatever it says.
struct Leave {
  static constexpr uint32_t good = 180000;         // a question, and an answer of up to 2 minutes
  static constexpr uint32_t most = 22000;          // sound in one go, if the host says nothing: its longest question is 15 s
  std::atomic<uint32_t> at{0};
  void call(uint32_t now) { at.store(now | 1); }
  bool ask(uint32_t now) {
    const uint32_t t = at.load();
    if (!t || now - t >= good) return false;
    at.store(now | 1);
    return true;
  }
  bool tooLong(uint32_t now) const { const uint32_t t = at.load(); return !t || (int32_t(now - t) > 0 && now - t >= most); }
  void expire(uint32_t now) {
    uint32_t t = at.load();
    if (t && int32_t(now - t) >= int32_t(good)) at.compare_exchange_strong(t, 0);
  }
  void end() { at.store(0); }
};

// The SDK hands over a message in as many pieces as TCP delivered it.
struct Inbox {
  static constexpr size_t room = 32 + sizeof(Header) + maxBody;
  uint8_t* data = nullptr;
  size_t have = 0;
  // The length of a complete message, else 0.
  size_t add(const char* piece, int len, int offset, int total) {
    if (offset == 0) have = 0;
    if (!data || len <= 0 || total < int(32 + sizeof(Header)) || total > int(room) ||
        offset != int(have) || offset + len > total) return 0;
    memcpy(data + have, piece, len);
    have += len;
    return int(have) == total ? have : 0;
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

// One video worker, one voice dialer. Serialize the checks and synchronous
// allocations, never connection, I/O or teardown. A racing video request
// reserves the next turn even before the current voice allocation ends.
class SocketAdmission {
  static constexpr unsigned dialer = 1, video = 2;
  std::atomic<unsigned> bits{0};
 public:
  bool tryVoice() {
    unsigned idle = 0;
    return bits.compare_exchange_strong(idle, dialer);
  }
  bool tryVideo() { return !(bits.fetch_or(video) & dialer); }
  bool videoWanted() const { return bits.load() & video; }
  void endVoice() { bits.fetch_and(~dialer); }
  void endVideo() { bits.fetch_and(~video); }  // also withdraw an obsolete request
};

// Internal DMA heap. Charge each allocation once, before making it. Keep
// the original model gate and hard floor. A live V34 went from 30032 free
// to a minimum of 13992 and permanently lost voice. Drop the optional
// connection first and give the microphone priority when memory recovers.
constexpr uint32_t roomToStart = 48000, blockToStart = 12000, roomToStay = 20000;
constexpr uint32_t networkFloor = roomToStay + 4000;
constexpr uint32_t networkStack = 6144, taskOverhead = 1024;
constexpr uint32_t sdkStack = 6144, transportBudget = 5856; // WS + WSS, client, queues, TCB
constexpr uint32_t beforeSocket = networkFloor + sdkStack + transportBudget;
constexpr uint32_t beforeNetwork = beforeSocket + networkStack + taskOverhead;
constexpr uint32_t beforeSdkTask = networkFloor + sdkStack + taskOverhead;
constexpr uint32_t beforeMic = roomToStay + 12000;  // I2S DMA, mic task and driver
inline bool canAllocate(uint32_t free, uint32_t largest, uint32_t needed) {
  return free >= needed && largest >= blockToStart;
}
// Only after reserving the next video start. Recheck actual RAM instead
// of waiting for the dialer's stop event. No timeout bypasses this check.
inline uint32_t videoRetryMs(uint32_t free, uint32_t largest) {
  return canAllocate(free, largest, beforeSocket) ? 0 : 40;
}
// One writer (video_tx). Count time per demand, not per JPEG. Gaps in
// a 1 Hz stream can release the allocation slot without losing the timer.
struct VideoRecovery {
  enum Fault { clear, total, block, both };
  std::atomic<Fault> fault{clear}; // read only by the display
  uint32_t session = 0, since = 0, lastFresh = 0;
  void reset() { session = 0; fault.store(clear); }

  template<class Free, class Largest>
  uint32_t poll(SocketAdmission& slot, uint32_t now, uint32_t tag, uint32_t queued,
                uint64_t ageUs, bool paused, Free freeBytes, Largest largest,
                std::atomic<bool>& networkStarted, std::atomic<bool>& networkLow) {
    const bool fresh = tag && tag == queued && ageUs < 300000;
    if (tag != session || (!fresh && (paused || now - lastFresh >= 1500))) reset();
    if (!fresh) {
      slot.endVideo();
      if (!session) return 40;
    } else {
      lastFresh = now; // one forced step picture can outlive its 1 ms hint
      if (!slot.tryVideo()) return 1;
    }
    const uint32_t free = freeBytes(), piece = largest();
    if (!videoRetryMs(free, piece)) {
      reset();
      return fresh ? 0 : 40;
    }
    if (fresh && networkStarted.load()) networkLow.store(true);
    if (!session) { session = tag; since = now; }
    if (now - since >= 4000)
      fault.store(piece < blockToStart ? (free < beforeSocket ? both : block) : total);
    return 40;
  }
};

// The owner makes both SDK calls synchronously. A separate display task
// can see which one is slow, but never stops or destroys anyone's client.
struct SocketClose {
  enum Step { idle, stopping, destroying, draining };
  std::atomic<uint64_t> stamp{0};
  template<class Clock>
  Step overdue(Clock clock) const {
    const auto seen = stamp.load();
    if (!seen || uint32_t(clock() - uint32_t(seen)) < 5000 || seen != stamp.load()) return idle;
    return Step(seen >> 32);
  }
  template<class Clock, class Stop, class Settle, class Destroy>
  void run(bool started, Clock clock, Stop stop, Settle settle, Destroy destroy) {
    if (started) {
      stamp.store((uint64_t(stopping) << 32) | clock());
      stop();
      stamp.store(0);
      settle();
    }
    stamp.store((uint64_t(destroying) << 32) | clock());
    destroy();
    stamp.store(0);
  }
};

// The SDK echoes the opaque registration argument. Never dereference it.
// Invalidate before shutdown, even when start itself failed.
struct VoiceEvents {
  uintptr_t next = 0;  // only the single network owner advances this
  std::atomic<uintptr_t> active{0};
  std::atomic<unsigned> users{0};
  void* begin() {
    if (!++next) ++next;
    active.store(next);
    return reinterpret_cast<void*>(next);
  }
  bool accepts(void* arg) const { return arg && uintptr_t(arg) == active.load(); }
  // The initial check alone grants no access, even to the SDK event data.
  // With sequentially consistent operations, either the second check sees
  // revocation or the owner sees this count before reusing any state.
  class Lease {
    VoiceEvents& owner;
    bool valid = false;
   public:
    Lease(VoiceEvents& events, void* arg) : Lease(events, arg, []() {}) {}
    template<class AfterCheck>
    Lease(VoiceEvents& events, void* arg, AfterCheck afterCheck) : owner(events) {
      if (!owner.accepts(arg)) return;
      afterCheck();
      owner.users.fetch_add(1);
      valid = owner.accepts(arg);
      if (!valid) owner.users.fetch_sub(1);
    }
    Lease(const Lease&) = delete;
    Lease& operator=(const Lease&) = delete;
    ~Lease() { if (valid) owner.users.fetch_sub(1); }
    explicit operator bool() const { return valid; }
  };

  // Only voice_net calls this, outside every lock and before SDK teardown.
  // No timeout can release a writer that has already been admitted.
  template<class Clock, class Yield>
  void retire(std::atomic<bool>& lost, SocketClose& watch, Clock clock, Yield pause) {
    active.store(0);
    lost.store(true);
    watch.stamp.store((uint64_t(SocketClose::draining) << 32) | clock());
    while (users.load()) pause();
    watch.stamp.store(0);
  }
};

enum class Pressure { normal, shedNetwork, pauseAudio };
inline Pressure pressure(uint32_t free) {
  return free < roomToStay ? Pressure::pauseAudio :
         free < networkFloor ? Pressure::shedNetwork : Pressure::normal;
}

// A single good reading is insufficient to restart I2S after pressure.
struct Recovery {
  bool timing = false;
  uint32_t since = 0;
  bool ready(uint32_t now, bool stopped, bool idle, uint32_t free, uint32_t largest) {
    if (!stopped || !idle || !canAllocate(free, largest, beforeMic)) {
      timing = false;
      return false;
    }
    if (!timing) { timing = true; since = now; }
    return now - since >= 5000;
  }
};

// Only one owner at a time. Capture owns the plan until it starts a dialer.
// On exit the dialer publishes the next attempt before releasing ownership.
struct Retry {
  uint32_t at = 0, wait = 0, next = 5000;
  bool due(uint32_t now) const { return now - at >= wait; }
  void finish(uint32_t now, bool talked, bool pressure) {
    at = now;
    if (pressure) { wait = next = 60000; return; }
    if (talked) { wait = 1000; next = 5000; return; }
    wait = next;
    next = next < 30000 ? next * 2 : 60000;
  }
};

// Whoever stands before the car can see that its microphone is on: grey while the sound stays in the
// car, red while it goes to the host. No mark: the microphone is off, also while the car speaks.
enum Mark { off, listening, sending };
// In the top line between the status (up to x = 240) and CAL/BACK (from x = 261).
template<class Display>
void drawMark(Display& lcd, int mark) {
  if (mark == off) return;
  const uint16_t ink = mark == sending ? 0xf800 : 0xbdf7;
  lcd.fillRect(247, 3, 7, 9, ink);                 // the capsule
  lcd.fillRect(244, 8, 1, 6, ink);                 // the bow around it
  lcd.fillRect(256, 8, 1, 6, ink);
  lcd.fillRect(244, 14, 13, 1, ink);
  lcd.fillRect(250, 15, 1, 4, ink);                // the stand
  lcd.fillRect(246, 19, 9, 1, ink);
}
}
