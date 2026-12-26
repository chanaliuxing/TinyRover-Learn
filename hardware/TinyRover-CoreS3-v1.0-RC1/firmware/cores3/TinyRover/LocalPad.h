#pragma once
#include "Gate.h"

// Called under Guard on every actual touch sample. Never renew on a timer.
struct LocalPad {
  int heldAction = 0;
  void sample(Gate& gate, const Data& dataNow, uint32_t now,
              int count, int action, bool newTouch) {
    if (count > 1 || (newTouch && action == 0)) {
      if (gate.mode != LOCK) gate.stop(now, "stop");
    } else if (newTouch && action > 0) {
      gate.authorize(LOCAL, now, dataNow);
      heldAction = action;
    }
    if (heldAction && (count != 1 || action != heldAction)) {
      if (gate.mode == LOCAL) gate.stop(now, "released");
      heldAction = 0;
    }
    gate.holdLocal(heldAction, now, dataNow);
  }
  bool deferRefresh(int count, bool moving) const {
    return count != 0 || moving;
  }
};
