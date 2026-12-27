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

// An unused rover on battery rests, never off and never offline: Wi-Fi stays connected in its
// saving mode, screen dark, no pictures, no ranges, motors locked. The console asking for
// pictures wakes it at once, and so does a touch or USB power.
struct Standby {
  static constexpr uint32_t wait = 300000, quiet = 10000;
  bool resting = false, started = false;
  uint32_t since = 0, asked = 0;
  // wanted: 1 the console asks for pictures, 0 it does not, -1 not known (no recent word)
  bool tick(uint32_t now, int vbus, bool busy, int wanted) {
    if (!started || busy || vbus == 1 || (!resting && vbus != 0)) {
      started = true;
      since = asked = now;
      return resting = false;
    }
    if (wanted == 1) {
      asked = now;
      if (resting) since = now;         // woken: a full wait again
      return resting = false;
    }
    if (!resting && now - since >= wait && now - asked >= quiet) resting = true;
    return resting;
  }
};
