#pragma once
#include <stdint.h>

// A valid I2C sample with invalid distance still proves that the sensor is alive.
struct RangeRetry {
  bool running = false, attempted = false;
  uint32_t last = 0, attempt = 0;
  bool due(uint32_t now) {
    if (running && now - last >= 1000) running = false;
    if (running || (attempted && now - attempt < 2000)) return false;
    attempted = true;
    attempt = now;
    return true;
  }
  void start(bool ok, uint32_t now) { running = ok; last = now; }
};
