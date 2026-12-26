// The recorded BL failure against the real Gate clock, over an in-order link
// that repairs one lost packet the way TCP does: after three later packets.
#include "../firmware/cores3/TinyRover/Gate.h"
#include <algorithm>
#include <cassert>
#include <cstring>
#include <vector>

struct Packet { unsigned sent; bool hold; };
struct Result { unsigned cut; unsigned stale; bool restarted; };

// Milliseconds. lost < 0 means no loss.
static std::vector<unsigned> deliver(const std::vector<Packet>& p, int lost, unsigned oneWay) {
  std::vector<unsigned> at;
  unsigned head = 0;
  for (size_t i = 0; i < p.size(); ++i) {
    unsigned t = p[i].sent + oneWay;
    if (int(i) == lost) t = (i + 3 < p.size() ? p[i + 3].sent : p[i].sent + 400) + 3 * oneWay;
    head = std::max(head, t);
    at.push_back(head);
  }
  return at;
}
static Result play(const std::vector<Packet>& p, const std::vector<unsigned>& at, unsigned end) {
  Gate g;
  Data d;
  g.beat(0);
  Result r = {0, 0, false};
  size_t next = 0;
  bool started = false;
  for (unsigned t = 0; t < end; ++t) {
    for (; next < p.size() && at[next] == t; ++next) {
      if (!p[next].hold) { g.beat(t); continue; }
      auto what = g.holdWeb(g.arm, 7, 7, t, d);
      if (!strcmp(what, "stale")) ++r.stale;
      if (!strcmp(what, "accepted")) started = true;
    }
    if (t % 4 == 0) g.tick(t, d);
    if (started && !g.moving && !r.cut) r.cut = t;
    if (r.cut && g.moving) r.restarted = true;
  }
  return r;
}
static std::vector<Packet> traffic(unsigned hold, unsigned beat, unsigned end) {
  std::vector<Packet> p;
  for (unsigned t = 10; t < end; t += hold) p.push_back({t, true});
  for (unsigned t = 0; t < end; t += beat) p.push_back({t, false});
  std::stable_sort(p.begin(), p.end(),
                   [](const Packet& a, const Packet& b) { return a.sent < b.sent; });
  return p;
}
static unsigned cuts(unsigned hold, unsigned beat, unsigned oneWay) {
  auto p = traffic(hold, beat, 2000);
  unsigned bad = 0;
  for (size_t lost = 3; lost + 8 < p.size(); ++lost) {
    auto r = play(p, deliver(p, int(lost), oneWay), 1900);
    assert(!r.restarted);  // Late packets never restart a stopped gesture.
    bad += r.cut != 0;
  }
  return bad;
}

int main() {
  // Receipt times on the rover from 03-hold.csv, gesture 7, relative to serial
  // 931. Serials 933-937 have no logged receipt: they are placed at the normal
  // delay, and 937 inside the range allowed by the recorded cutoff.
  std::vector<Packet> log = {{0, true}, {53, true}, {107, true}, {161, true}, {219, true},
                             {423, true}, {432, true}, {436, true}, {446, true}, {493, true}};
  for (unsigned t = 0; t < 500; t += 90) log.push_back({t, false});
  std::stable_sort(log.begin(), log.end(),
                   [](const Packet& a, const Packet& b) { return a.sent < b.sent; });
  auto r = play(log, deliver(log, -1, 0), 700);
  assert(r.cut >= 419 && r.cut <= 424 && r.stale == 5 && !r.restarted);

  // One lost packet at every position. The old spacing loses holds, the new does not.
  assert(cuts(53, 90, 25) > 0);
  for (unsigned oneWay = 5; oneWay <= 30; ++oneWay) assert(cuts(29, 48, oneWay) == 0);

  // The cutoff itself is unchanged: a dead link still stops within 200 ms + tick.
  static_assert(Gate::webHoldTimeout == 200, "cutoff changed");
  auto dead = traffic(29, 48, 500);
  auto when = deliver(dead, -1, 10);
  unsigned last = 0;
  for (size_t i = 0; i < dead.size(); ++i)
    if (dead[i].hold) last = when[i];
  r = play(dead, when, 1200);
  assert(r.cut >= last + 200 && r.cut <= last + 204);
}
