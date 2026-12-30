#pragma once
#include "Gate.h"

// Called under Guard on every actual touch sample. Never renew on a timer.
struct LocalPad {
  int heldAction = 0;
  bool consumed = false;
  void sample(Gate& gate, const Data& dataNow, uint32_t now,
              int count, int action, bool newTouch) {
#if TINYROVER_GUIDE == 1
    gate.guideTouchAt = now;
    gate.guideClear = count == 0;
    if (count) {
      gate.guideStill = false;
      gate.guideFrame = 0;
      if (gate.mode == GUIDED) {
        gate.stop(now, "touch");
        ++gate.touches;
        heldAction = 0;
        consumed = true;
      }
    }
#endif
    // Any finger ends a run by itself, and that same touch starts nothing else.
    if (count && gate.mode == ROAM) {
      gate.stop(now, "touch");
      ++gate.touches;
      heldAction = 0;
      consumed = true;
    }
    if (consumed) {
      consumed = count != 0;
      return;
    }
    if (count > 1 || (newTouch && action == 0)) {
      if (gate.mode != LOCK) gate.stop(now, "stop");
      ++gate.touches;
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
