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
