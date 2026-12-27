#pragma once
#include <stdint.h>

// Evade selection adapted from iRobot Create 3 coverage_state_machine.cpp.
// Copyright 2021 iRobot Corporation. See licenses/iRobot-Create3-BSD.txt.
// The car has three steering choices, not a differential drive. Compare
// discrete attempts within one recovery episode instead of global poses.
struct RoamMemory {
  uint8_t failed = 0;
  uint32_t failedAt = 0;
  void blocked(int choice, uint32_t now) {
    if (now - failedAt >= 30000) failed = 0;
    failed |= 1u << choice;
    failedAt = now;
  }
  int evade(int preferred, uint32_t now) {
    if (now - failedAt >= 30000) failed = 0;
    // Reject previous attempts, bounded by the three distinct actions.
    const int candidates[] = {0, preferred, 3 - preferred}; // preferred is 1 or 2
    for (int direction : candidates) {
      if (!(failed & (1u << direction))) return direction;
    }
    return -1;
  }

  // SmartRTL-style reverse traversal. Independent implementation using
  // relative distance samples, not ArduPilot position or HAL types.
  struct Crumb { uint32_t at; uint16_t mm; uint8_t steering; };
  static constexpr unsigned capacity = 32;
  Crumb path[capacity] = {};
  unsigned head = 0, count = 0;
  bool curved() const {
    for (unsigned j = 1; j <= count; ++j)
      if (path[(head + capacity - j) % capacity].steering) return true;
    return false;
  }
  void clearPath() { count = head = 0; }
  void push(uint32_t now, unsigned mm, int steering) {
    if (!mm) return;
    path[head] = {now, uint16_t(mm), uint8_t(steering)};
    head = (head + 1) % capacity;
    if (count < capacity) ++count;
  }
  // Consume measured reverse movement, including the straight startup.
  // Same wheel angle in reverse traces an arc with opposite yaw.
  int retrace(uint32_t now, unsigned mm) {
    while (count) {
      unsigned i = (head + capacity - 1) % capacity;
      Crumb& c = path[i];
      if (now - c.at >= 12000) { clearPath(); break; }
      if (mm < c.mm) {
        c.mm -= mm;
        return c.steering;
      }
      mm -= c.mm;
      head = i;
      --count;
    }
    return -1;
  }
};
