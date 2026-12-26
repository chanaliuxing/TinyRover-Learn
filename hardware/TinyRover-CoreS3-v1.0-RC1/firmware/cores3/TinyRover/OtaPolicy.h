#pragma once
#include <stdint.h>
#include <stddef.h>
#include <string.h>

namespace trUpdate {
inline uint32_t get32(const uint8_t* p) {
  return uint32_t(p[0]) << 24 | uint32_t(p[1]) << 16 | uint32_t(p[2]) << 8 | p[3];
}
inline bool accepts(const uint8_t* manifest, uint32_t currentVersion, size_t capacity) {
  return !memcmp(manifest, "TRS3", 4) && get32(manifest+4) > currentVersion &&
         get32(manifest+8) >= 1024 && get32(manifest+8) <= capacity;
}
struct Health {
  uint32_t session=0, first=0, last=0, seq=0, count=0;
  void ack(uint32_t now, uint32_t tag, uint32_t frame) {
    if (!tag || !frame) return;
    if (tag != session || now-last >= 800) {
      session=tag; first=now; seq=count=0;
    }
    if (frame <= seq) return;
    last=now; seq=frame; ++count;
  }
  bool ready(uint32_t now, uint32_t tag, bool connected) const {
    return connected && tag && session==tag && count>=3 && now-last<500 && last-first>=5000;
  }
};
enum Decision { WAIT, ACCEPT, ROLLBACK };
inline Decision decide(uint32_t elapsed, bool healthy) {
  return elapsed >= 60000 ? ROLLBACK : healthy ? ACCEPT : WAIT;
}

// Only the last successful step may alter otadata. Flash never points to a partial upload.
template<typename Sink> bool install(Sink& sink, uint32_t size, uint8_t* buf, size_t capacity) {
  if (!size || !capacity || !sink.begin()) return false;
  for (uint32_t pos=0; pos<size;) {
    size_t n = size-pos < capacity ? size-pos : capacity;
    if (!sink.receive(buf,n) || !sink.write(buf,n)) {
      sink.abort(); return false;
    }
    pos+=n;
  }
  return sink.finish() && sink.readback(buf,capacity,size) && sink.activate();
}
}
