#pragma once
#include <stdint.h>

// Which computer the rover talks to. Two are remembered, both with the same pairing key: the one in
// use and the other one. A move is a trial: motors stay locked until the new host has proved itself,
// and any other outcome, a crash or a power cut included, ends with the host that worked before.
// The other computer stays remembered until a new one has proved itself: a mistyped address costs nothing.
namespace hostSwitch {
enum Phase : uint32_t { Settled, Asked, Trying };
struct Record {
  uint32_t magic = 0, active = 0, other = 0, trying = 0, phase = Settled, fails = 0;   // addresses: a.b.c.d is a<<24|...
};
constexpr uint32_t magic = 0x54524831, silence = 180000;

inline bool local(uint32_t ip) {       // private addresses only, and none that names a whole network
  const uint32_t last = ip & 255;
  return last && last != 255 && (ip >> 24 == 10 || ip >> 16 == 0xc0a8 || ip >> 20 == 0xac1);
}
inline bool valid(const Record& r) {
  return r.magic == magic && local(r.active) && (!r.other || (local(r.other) && r.other != r.active)) &&
         r.phase <= Trying && (r.phase == Settled || (local(r.trying) && r.trying != r.active));
}
struct Boot {
  bool trial = false, write = false;    // `write` must reach the flash before the trial's host is used
};
// At every start. A trial that is found still running did not succeed.
inline Boot boot(Record& r, uint32_t first) {
  Boot b;
  if (!valid(r)) {
    r = {};
    r.magic = magic;
    r.active = first;
  } else if (r.phase == Asked) {
    r.phase = Trying;
    b.trial = b.write = true;
  } else if (r.phase == Trying) {
    r.phase = Settled;
    r.trying = 0;
    if (r.fails < 4) ++r.fails;
    b.write = true;
  }
  return b;
}
inline bool ask(Record& r, uint32_t ip) {
  if (!valid(r) || r.phase != Settled || !local(ip) || ip == r.active) return false;
  r.trying = ip;
  r.phase = Asked;
  r.fails = 0;
  return true;
}
inline void proved(Record& r) {
  r.other = r.active;
  r.active = r.trying;
  r.trying = 0;
  r.phase = Settled;
  r.fails = 0;
}
// The host in use has not spoken once since the start, although Wi-Fi works: 3 minutes at first, up to 48
// after failures. A computer that only sleeps or is updated in the middle never loses the rover.
// A voice build already using its dedicated Deck must stay there when the Deck sleeps.
// Explicit ask(), trial confirmation and rollback are independent of this timeout.
inline bool lost(Record& r, uint32_t silentMs, uint32_t voiceHost = 0) {
  if (voiceHost && voiceHost == r.active) return false;
  if (!valid(r) || r.phase != Settled || !r.other || silentMs < silence << r.fails) return false;
  r.trying = r.other;
  r.phase = Asked;
  return true;
}
}
