#pragma once
#include <stdint.h>

// Only authenticated HB packets use this hint. A legacy host always gets full RGB.
// Calls to hint() and period() are serialized by the existing Guard.
// One sharp picture after each timed step, so a slow stream still shows the result.
// Pictures older than 100 ms are dropped, so this one was exposed at rest.
struct StepPicture {
  static constexpr uint32_t settle = 300, expire = 3000;
  uint32_t taken = 0;
  bool due(uint32_t step, bool latest, bool moving, uint32_t ended, uint32_t now) const {
    return step && step != taken && latest && !moving && now - ended >= settle && now - ended < expire;
  }
};
struct VideoDemand {
  static constexpr uint16_t idle = 1000, pause = 65535;
  uint32_t session = 0, at = 0;
  uint16_t requested = 0;

  void hint(uint32_t tag, uint32_t key, uint32_t now) {
    session = tag;
    at = now;
    requested = 0;
    if ((key >> 16) != 0x5452u) return;
    const uint16_t ms = uint16_t(key);
    if (ms == 75 || ms == 200 || ms == idle || ms == pause) requested = ms;
  }
  // 1 pictures asked for, 0 not, -1 no fresh word from this session
  int wanted(uint32_t tag, uint32_t now) const {
    return !tag || tag != session || now - at >= 500 ? -1 : requested != pause;
  }
  uint16_t period(uint32_t tag, uint32_t now, bool force) const {
    return (force || tag != session || now - at >= 500) ? 0 : requested;
  }
};

// One timer per split-video connection. A slow stream or a camera stall is
// not a pause. In standby a 1 Hz heartbeat outlives the 500 ms hint.
struct VideoIdle {
  bool timing = false;
  uint32_t since = 0;
  bool retire(uint32_t now, bool packet, bool resting, uint32_t period, bool locked) {
    if (packet || locked || (!resting && period != VideoDemand::pause)) {
      timing = false;
      return false;
    }
    if (!timing) { timing = true; since = now; }
    return now - since >= 3000;
  }
};
