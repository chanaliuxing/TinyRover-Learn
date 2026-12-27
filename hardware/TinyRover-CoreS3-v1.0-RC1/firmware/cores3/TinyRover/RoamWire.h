#pragma once
// Signed ROAM v2, shared by firmware and loopback harness. No networking or GPIO here.
#include "Gate.h"
#include <stdio.h>
#include <stdarg.h>

// Local profile only. No default is evidence of a calibrated car.
#if defined(__has_include) && !defined(TR_ROAM_TEST)
# if __has_include("RoamLocal.h")
#  include "RoamLocal.h"
# endif
#endif
#ifndef TR_ROAM_PROFILE
# define TR_ROAM_PROFILE 0U
#endif

inline const char* roamCommand(Gate& g, const Data& d, uint32_t now, uint32_t key,
                               uint32_t seq, const char* action, uint32_t ms,
                               uint32_t seen, uint32_t seed, const char* deviceId = nullptr) {
#ifdef TR_ROAM_DEVICE
  if (!deviceId || strcmp(TR_ROAM_DEVICE, deviceId)) return "profile_mismatch";
#else
  (void)deviceId;
#endif
  // AUTO and the six diagnostic actions are deliberately distinct from V22's STOP placeholder.
  const bool automatic = !strcmp(action, "AUTO");
  const int a = automatic ? 0 : actionOf(action);
  if (!automatic && a != 1 && a != 2 && (a < 5 || a > 8)) return "invalid";
  if (automatic && !TR_ROAM_PROFILE) return "uncalibrated";
  if (g.mode == ROAM && a != g.roam.testAction) return "busy";
  if ((g.mode == ROAM) != (ms == 0)) return "invalid";
  if (ms && (automatic ? (ms != 10000 && ms != 30000 && ms != 120000) : ms != 10000))
    return "invalid";
#if TR_ROAM_PROFILE
  if (g.mode != ROAM) loadRoamProfile(g.roamSettings);
#endif
  return g.roamWeb(key, seq, ms, seen, seed, now, d, a);
}

// Preserve shared lines (F->FL); release changed lines before setting new lines.
// No illegal opposing pair may be applied even if an invalid mask is requested.
template <class Write>
inline int applyRelays(int prev, int mask, Write write) {
  if ((mask & ~15) || (mask & 3) == 3 || (mask & 12) == 12) mask = 0;
  if (prev == mask) return mask;
  for (int j = 0; j < 4; ++j)
    if (prev < 0 || ((prev & ~mask) & (1 << j))) write(j, false);
  for (int j = 0; j < 4; ++j)
    if ((mask & (prev < 0 ? 15 : ~prev)) & (1 << j)) write(j, true);
  return mask;
}

struct RoamJson {
  char* out;
  size_t room, used;
  bool add(const char* format, ...) {
    if (used >= room) return false;
    va_list args;
    va_start(args, format);
    int n = vsnprintf(out + used, room - used, format, args);
    va_end(args);
    if (n < 0 || size_t(n) >= room - used) return false;
    used += size_t(n);
    return true;
  }
};

// Zero means omit the entire field. The caller appends its own closing brace at the old cursor.
inline size_t appendRoam(char* out, size_t room, const Gate& g) {
  if (!g.roamRun) return 0;
  const Roam& r = g.roam;
  RoamJson b{out, room, 0};
  if (!b.add(",\"roam\":{\"v\":2,\"seed\":%u,\"last\":%u,\"run\":%u,\"at\":%u,\"why\":\"%s\",\"phase\":%u,\"steer\":%d,"
             "\"speed\":%d,\"behind\":%d,\"backs\":%d,\"stuck\":%d,\"legs\":[",
             unsigned(r.initialSeed), unsigned(r.last), unsigned(g.roamRun), unsigned(g.roamAt), g.roamWhy, unsigned(r.phase),
             r.rolling ? r.steer : 0, int(r.v * 1000), r.behind, r.backs, r.stuck)) return 0;
  const uint32_t first = r.legNumber > Roam::legs ? r.legNumber - Roam::legs + 1 : 1;
  for (uint32_t i = first; i && i <= r.legNumber; ++i) {
    const Roam::Leg& l = r.log[i % Roam::legs];
    if (!b.add("%s[%u,%u,%u,%u,%u,%u,%u,%u,%u,%u,%u,%u,%u]", i == first ? "" : ",",
               unsigned(l.number), unsigned(l.phase), unsigned(l.steer), unsigned(l.start),
               unsigned(l.end), unsigned(l.rolled), unsigned(l.why), unsigned(l.kind),
               unsigned(l.on), unsigned(l.turn), unsigned(l.powered), unsigned(l.flags),
               unsigned(l.drive))) return 0;
  }
  return b.add("]}") ? b.used : 0;
}
