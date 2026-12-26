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
