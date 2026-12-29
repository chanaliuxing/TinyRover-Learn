// Whatever happens during a move, the rover ends with a host that has proved itself.
#include "../firmware/cores3/TinyRover/HostPolicy.h"
#include <cassert>
#include <initializer_list>
using namespace hostSwitch;
constexpr uint32_t mac = 0x0a000080, deck = 0x0a00000b, third = 0xc0a80105;
int main() {
  for (uint32_t bad : {0u, 0x08080808u, 0x7f000001u, 0x0a000000u, 0x0a0000ffu, 0xac200001u, 0xe0000001u}) assert(!local(bad));
  assert(local(mac) && local(third) && local(0xac1f0001));

  Record r;                                       // never moved, or a damaged note
  Boot b = boot(r, mac);
  assert(!b.trial && !b.write && r.active == mac && !r.other && valid(r));
  Record odd = r; odd.phase = Asked;              // asked for nothing
  boot(odd, mac); assert(odd.phase == Settled && odd.active == mac);
  odd = r; odd.other = mac; boot(odd, deck); assert(odd.active == deck && !odd.other);

  assert(!ask(r, mac) && !ask(r, 0x08080808) && r.phase == Settled);
  assert(ask(r, deck) && r.active == mac && !ask(r, third));

  Record cut = r;                                 // power lost before, during and after the trial's start
  b = boot(cut, mac); assert(b.trial && b.write && cut.phase == Trying && cut.active == mac);
  b = boot(cut, mac); assert(!b.trial && b.write && cut.phase == Settled && cut.active == mac && !cut.other && !cut.trying);
  b = boot(cut, mac); assert(!b.trial && !b.write && cut.active == mac);

  b = boot(r, mac); proved(r);
  assert(valid(r) && r.active == deck && r.other == mac && r.phase == Settled);
  b = boot(r, mac); assert(!b.trial && r.active == deck);         // the built-in address no longer counts
  assert(!lost(r, 0xffffffff, deck) && r.active == deck && r.phase == Settled);
  Record away = r;
  assert(lost(away, silence, mac) && away.trying == mac);
  assert(ask(r, mac)); boot(r, mac); proved(r); assert(r.active == mac && r.other == deck);
  assert(ask(r, third)); boot(r, mac); boot(r, mac);              // a wrong address: the good one is kept
  assert(r.active == mac && r.other == deck && r.phase == Settled && valid(r)); r.fails = 0;

  Record alone; boot(alone, mac);
  assert(!lost(alone, 0xffffffff));               // knows no other: stays
  assert(!lost(r, 179999) && r.phase == Settled);
  uint32_t wait = 180000;
  for (int i = 0; i < 7; ++i) {                   // nobody answers: tries ever more rarely, never forgets either
    assert(!lost(r, wait - 1) && lost(r, wait));
    assert(boot(r, mac).trial && !boot(r, mac).trial);
    assert(r.active == mac && r.other == deck);
    if (i < 4) wait *= 2;
  }
  assert(wait == 48 * 60000u);
  lost(r, wait); boot(r, mac); proved(r); assert(r.active == deck && !r.fails);
}
