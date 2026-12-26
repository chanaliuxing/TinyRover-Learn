// REL followed at once by STOP, as the Deck ends every gesture, on the real Gate.
#include "../firmware/cores3/TinyRover/Gate.h"
#include <cassert>
#include <cstring>

int main() {
  Data d;
  auto is = [](const char* a, const char* b) { return !strcmp(a, b); };
  Gate g;
  g.arm = 7;
  g.beat(1000);
  assert(is(g.holdWeb(7, 1, 1, 1010, d), "accepted") && g.moving == 1);
  assert(is(g.releaseWeb(7, 1, 1100), "released") && g.moving == 0 && g.mode == WEB_BENCH);
  g.stop(1101, "stop");
  assert(g.mode == LOCK && g.arm == 8 && g.moving == 0);

  // Anything late from the old gesture is refused, before and after the next HB.
  assert(is(g.holdWeb(7, 1, 1, 1102, d), "locked"));
  assert(is(g.releaseWeb(7, 1, 1103), "locked"));
  g.beat(1110);
  assert(g.mode == WEB_BENCH && g.arm == 8 && g.webGesture == 0);
  assert(is(g.holdWeb(7, 1, 1, 1111, d), "locked"));
  assert(is(g.holdWeb(7, 2, 1, 1112, d), "locked") && g.moving == 0);

  // A new press needs the new arm and the 200 ms rest, counted from REL. STOP
  // does not extend the rest. "busy" does not use up the gesture number.
  assert(is(g.holdWeb(8, 1, 2, 1299, d), "busy") && g.moving == 0);
  assert(is(g.holdWeb(8, 1, 2, 1300, d), "accepted") && g.moving == 2);

  // STOP alone also ends a hold (REL lost with the sender), with the same fence.
  g.stop(1350, "stop");
  assert(g.moving == 0 && g.arm == 9 && is(g.holdWeb(8, 1, 2, 1351, d), "locked"));

  // The arm is the only fence: after LOCK and HB, gesture numbers start again.
  g.beat(1400);
  assert(is(g.holdWeb(9, 1, 2, 1600, d), "accepted"));
}
