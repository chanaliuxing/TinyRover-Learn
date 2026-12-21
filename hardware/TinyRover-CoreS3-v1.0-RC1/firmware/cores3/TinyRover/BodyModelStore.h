#pragma once

#include <cstring>
#include <Preferences.h>

#include "BodyModel.h"

// Keep calibration local to the board. The caller supplies a verified hardware profile ID
// and saves only completed, changed calibration state while outputs are released.
namespace BodyModelStore {
inline bool load(BodyModel& model, uint32_t profile) {
  Preferences nvs;
  if (!profile || !nvs.begin("body-model", true)) return false;
  BodyModel::Snapshot data{};
  const bool read = nvs.getBytesLength("table") == sizeof data &&
                    nvs.getBytes("table", &data, sizeof data) == sizeof data;
  nvs.end();
  return read && model.restore(data, profile);
}

inline bool save(const BodyModel& model, uint32_t profile) {
  Preferences nvs;
  if (!profile || !nvs.begin("body-model", false)) return false;
  const auto data = model.snapshot(profile);
  BodyModel::Snapshot readback{};
  const bool saved = nvs.putBytes("table", &data, sizeof data) == sizeof data &&
                     nvs.getBytes("table", &readback, sizeof readback) == sizeof readback &&
                     std::memcmp(&data, &readback, sizeof data) == 0;
  nvs.end();
  return saved;
}

inline bool clear(BodyModel& model) {
  Preferences nvs;
  if (!nvs.begin("body-model", false)) return false;
  const bool removed = !nvs.isKey("table") || nvs.remove("table");
  nvs.end();
  if (removed) model.reset();
  return removed;
}
}
