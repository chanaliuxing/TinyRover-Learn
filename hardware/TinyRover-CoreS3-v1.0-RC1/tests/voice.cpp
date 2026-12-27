#include "../firmware/cores3/TinyRover/VoiceCore.h"
#include <cassert>
#include <vector>
using namespace voice;
int main() {
  // A quiet room sends nothing, a voice opens the gate, 1.5 s of quiet closes it.
  SoundGate g;
  for (int i = 0; i < 200; ++i) assert(g.push(20, false) == SoundGate::quiet);
  assert(g.push(79, false) == SoundGate::quiet && g.push(400, false) == SoundGate::opens);
  for (int i = 0; i < SoundGate::hold - 1; ++i) assert(g.push(20, false) == SoundGate::on);
  assert(g.push(20, false) == SoundGate::closes && g.push(20, false) == SoundGate::quiet);
  const float floor = g.noise;
  assert(g.push(5000, false) == SoundGate::opens);
  for (int i = 0; i < 100; ++i) g.push(5000, false);
  assert(g.noise == floor);                         // a loud TV is not learned as silence
  SoundGate asked;
  assert(asked.push(5, true) == SoundGate::opens && asked.push(5, true) == SoundGate::on);
  int16_t flat[4] = {900, 900, 900, 900}, wave[4] = {100, -100, 100, -100};
  assert(level(flat, 4) == 0 && level(wave, 4) == 100 && level(wave, 0) == 0);

  // The ring: order, wrap, full, cancel. A piece that does not fit is refused whole.
  std::vector<int16_t> store(8);
  Speech s;
  int16_t out[8];
  uint8_t six[12] = {1, 0, 2, 0, 3, 0, 4, 0, 5, 0, 0xff, 0xff};
  assert(!s.push(six, 1));
  s.data = store.data();
  s.size = 8;
  assert(s.finished() && s.push(six, 6) && !s.finished() && !s.push(six, 3) && s.ready() == 6);
  assert(s.pop(out, 4) == 4 && out[0] == 1 && out[3] == 4);
  assert(s.push(six, 6) && s.pop(out, 8) == 8 && out[0] == 5 && out[1] == -1 && out[2] == 1 && out[7] == -1);
  s.finish();
  assert(s.finished() && s.pop(out, 8) == 0);
  s.push(six, 3);
  s.cancel();                                       // what came before is gone, what follows is not
  assert(s.push(six, 2) && s.ready() == 2 && s.pop(out, 8) == 2 && out[0] == 1);
  s.head = s.tail = s.cut = s.end = 0xfffffffeu;    // positions wrap
  assert(s.push(six, 5) && s.ready() == 5 && s.pop(out, 8) == 5 && out[4] == 5);
  s.push(six, 5);
  s.drop();
  assert(s.ready() == 0);

  // One device at a time, and no change-over while the car drives.
  Turn t;
  assert(t.want(0, false, false, 0, true, false) == Turn::none);
  t.device = t.want(0, true, false, 0, true, false);
  assert(t.device == Turn::mic);
  assert(t.want(10, true, false, Turn::prebuffer - 1, false, false) == Turn::mic);
  assert(t.want(10, true, false, 100, true, false) == Turn::speaker);      // a short answer, complete
  assert(t.want(20, true, true, rate, false, false) == Turn::mic);         // drives: stays
  assert(t.want(519, true, false, rate, false, false) == Turn::mic);
  t.device = t.want(520, true, false, rate, false, false);
  assert(t.device == Turn::speaker);
  assert(t.want(2519, true, false, 0, false, false) == Turn::speaker);     // host is late: wait, then listen
  assert(t.want(2520, true, false, 0, false, false) == Turn::mic);
  assert(t.want(3000, true, false, 0, true, true) == Turn::speaker);
  assert(t.want(3249, true, false, 0, true, false) == Turn::speaker);      // no echo of the last word
  assert(t.want(3250, true, false, 0, true, false) == Turn::mic);
  assert(t.want(3300, true, true, 0, true, false) == Turn::speaker);       // keeps it, touches no bus
  assert(t.want(3301, false, true, 0, true, false) == Turn::none);         // an update or standby ends it
  Turn w;
  w.device = Turn::mic;
  assert(w.want(0xffffff00u, true, true, rate, false, false) == Turn::mic);
  assert(w.want(100, true, false, rate, false, false) == Turn::mic);       // clock wrap
  assert(w.want(400, true, false, rate, false, false) == Turn::speaker);
}
