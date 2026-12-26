#pragma once
#include <stdint.h>

// AXP2101 status 1 (VBUS good), status 2 bits 6:5 (battery current direction).
struct PanelPower {
  int vbus = -1, charging = -1, backlight = 1;
  void sample(bool ok, uint8_t input, uint8_t state) {
    const int direction = (state >> 5) & 3;
    vbus = ok ? int(bool(input & 0x20)) : -1;
    charging = ok && direction != 3 ? int(direction == 1) : -1;
  }
};

struct PanelIdle {
  uint32_t last = 0;
  bool started = false, dark = false, waking = false;
  void tick(uint32_t now, bool touched, bool moving) {
    if (!started || touched || moving) {
      started = true;
      last = now;
    }
    if (dark && touched) waking = true;
    if (!touched) waking = false;
    dark = now - last >= 10000;
  }
};

// Switches an unused rover off before it drains its battery. Only a sure "no USB power"
// counts: with USB, with an unknown reading, or while in use the wait starts again.
struct AutoOff {
  static constexpr uint32_t wait = 300000, warn = 30000;
  uint32_t since = 0;
  bool started = false;
  enum State { On, Warn, Off };
  State tick(uint32_t now, int vbus, bool busy) {
    if (!started || busy || vbus != 0) {
      started = true;
      since = now;
    }
    const uint32_t idle = now - since;
    return idle >= wait ? Off : idle >= wait - warn ? Warn : On;
  }
};
