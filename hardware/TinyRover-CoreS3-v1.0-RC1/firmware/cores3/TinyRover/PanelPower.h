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

// An unused rover on battery goes to standby, never off: radio off, screen dark, motors locked.
// A touch or USB power wakes it. Every minute it also goes online for a moment, and stays awake
// if the console asks for pictures. A page that was already open when it fell asleep does not
// count: the console must have been seen not asking first.
struct Standby {
  static constexpr uint32_t wait = 300000, nap = 60000, listen = 12000;
  enum State { Awake, Asleep, Listening };
  State state = Awake;
  uint32_t since = 0;
  bool started = false, armed = false;
  // wanted: 1 the console asks for pictures, 0 it does not, -1 not known (no link yet)
  State tick(uint32_t now, int vbus, bool busy, int wanted) {
    if (!started || busy || vbus == 1 || (state == Awake && vbus != 0)) {
      started = true;
      return enter(Awake, now);
    }
    const uint32_t passed = now - since;
    if (state == Awake) {
      if (passed < wait) return state;
      armed = false;
      return enter(Asleep, now);
    }
    if (state == Asleep) return passed >= nap ? enter(Listening, now) : state;
    if (wanted == 1 && armed) return enter(Awake, now);
    if (wanted == 0) armed = true;
    return wanted >= 0 || passed >= listen ? enter(Asleep, now) : state;
  }
 private:
  State enter(State next, uint32_t now) {
    state = next;
    since = now;
    return state;
  }
};
