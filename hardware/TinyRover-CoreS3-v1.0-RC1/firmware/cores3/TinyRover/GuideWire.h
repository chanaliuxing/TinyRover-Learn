#pragma once
#include <stdio.h>
#include <stdint.h>
#include <string.h>

#if TINYROVER_GUIDE_TOF1 == 1
static constexpr char guideDirection[] = "FTOF";
static constexpr char guideHello[] = ",\"guide\":2,\"guide_hw\":\"tof1\"}\n";
#else
static constexpr char guideDirection[] = "F";
static constexpr char guideHello[] = ",\"guide\":1}\n";
#endif

// On an authenticated packet only. The common receiver uses scanf, which also
// accepts signs, overflow, omitted spacing and an early NUL. Require the exact
// spelling of every field (including the only permitted direction).
static bool guideWire(const char* data, size_t n, unsigned tag, unsigned serial,
                      unsigned seq, unsigned arm, unsigned ms, unsigned ttl) {
  char expected[80];  // six 10-digit unsigned values, GUIDE, F or FTOF and seven spaces
  int length = snprintf(expected, sizeof expected, "%u %u GUIDE %u %u %s %u %u",
                        tag, serial, seq, arm, guideDirection, ms, ttl);
  return length > 0 && size_t(length) < sizeof expected && size_t(length) == n &&
         memcmp(data, expected, n) == 0;
}

// One volatile result in frame/state telemetry. An ordinary HB changes Gate::why,
// never this record. Only firmware literals are admitted as reasons.
struct GuideDone {
  uint32_t id = 0, arm = 0, seq = 0, end = 0;
  const char* result = nullptr;
  size_t append(char* out, size_t room, uint32_t currentId) const {
    if (!result || currentId != id || !room) return 0;
    int n = snprintf(out, room,
      ",\"guide_done\":{\"id\":%u,\"arm\":%u,\"seq\":%u,\"end\":%u,\"result\":\"%s\"}",
      unsigned(id), unsigned(arm), unsigned(seq), unsigned(end), result);
    return n > 0 && size_t(n) < room ? size_t(n) : 0;
  }
};
