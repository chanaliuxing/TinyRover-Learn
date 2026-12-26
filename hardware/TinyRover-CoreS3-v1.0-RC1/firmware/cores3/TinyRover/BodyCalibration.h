#pragma once

#include "BodyModel.h"
#include "Gate.h"

class BodyCalibration {
 public:
  enum class Phase { Idle, Baseline, Pressed, Settling, Finished, Aborted };

  explicit BodyCalibration(BodyModel& model) : model_(model), trial_(model, {10, 300, 2500, 45}) {}

  bool start(int action, uint32_t now, Gate& gate, const Data& data) {
    if (active() || (action != 1 && action != 2) || !gate.beginCalibration(now, data)) return false;
    action_ = action;
    bin_ = 0;
    beginWindow(now);
    return true;
  }

  // Serialized with step() by Guard. Never drives outputs from the IMU task.
  void observeImu(const Data& data) {
    if (phase_ != Phase::Pressed && phase_ != Phase::Settling) return;
    if (int32_t(data.imuAt - lastImuAt_) > 0) {
      trial_.gyro(data.imuAt, verticalRate(data));
      lastImuAt_ = data.imuAt;
    }
  }

  void step(uint32_t now, bool buttonHeld, Gate& gate, const Data& data) {
    if (!active()) return;
    if (!buttonHeld || !gate.keepCalibration(now, data)) {
      finish(gate, now, false, "calibration_aborted");
      return;
    }
    if (phase_ == Phase::Baseline) {
      if (now - stageAt_ > 2500) finish(gate, now, false, "baseline_timeout");
      else if (rangeWindow(now, data) && stationaryWindow()) press(now, gate, data);
      return;
    }

    observeImu(data);
    if (phase_ == Phase::Pressed && !gate.moving) {
      trial_.released(gate.ended, !strcmp(gate.why, "complete"));
      phase_ = Phase::Settling;
      count_ = 0;
      stageAt_ = gate.ended;
    }
    trial_.tick(now, true);
    if (trial_.phase() == BodyTrial::Phase::Aborted) {
      finish(gate, now, false, "trial_aborted");
      return;
    }
    if (phase_ != Phase::Settling || now - stageAt_ < 300 ||
        !rangeWindow(now, data) || !stationaryWindow()) return;

    const auto result = trial_.finish(now, true, true, window_, true);
    if (result == BodyModel::Sample::Rejected) {
      if (trial_.phase() == BodyTrial::Phase::Aborted) finish(gate, now, false, "sample_rejected");
      return;
    }
    dirty_ = true;
    const auto* stats = model_.stats(action_, bin_);
    if (stats->attempts >= 5 && uint64_t(stats->moved) * 5 >= uint64_t(stats->attempts) * 4) {
      // Collect two adjacent usable durations. Start from the shortest on each new sweep.
      if (bin_ && usablePair()) {
        finish(gate, now, true, "calibration_complete");
        return;
      }
      ++bin_;
    } else if (stats->attempts >= 5) {
      ++bin_;
    }
    if (bin_ == BodyModel::binCount) finish(gate, now, false, "no_reliable_range");
    else beginWindow(now);
  }

  bool active() const {
    return phase_ == Phase::Baseline || phase_ == Phase::Pressed || phase_ == Phase::Settling;
  }
  bool savePending() const { return dirty_ && !active(); }
  void saved() { dirty_ = false; }
  Phase phase() const { return phase_; }
  unsigned bin() const { return bin_; }
  int action() const { return action_; }

 private:
  BodyModel& model_;
  BodyTrial trial_;
  Phase phase_ = Phase::Idle;
  uint32_t stageAt_ = 0, lastFront_ = 0, lastRear_ = 0, lastImuAt_ = 0;
  unsigned count_ = 0, bin_ = 0;
  int action_ = 0;
  bool dirty_ = false;
  float axisX_ = 0, axisY_ = 0, axisZ_ = 1, bias_ = 0;
  std::array<float, 5> rates_{};
  BodyModel::RangeWindow window_{};

  void beginWindow(uint32_t now) {
    phase_ = Phase::Baseline;
    stageAt_ = now;
    count_ = 0;
  }

  void finish(Gate& gate, uint32_t now, bool complete, const char* why) {
    gate.stop(now, why);
    if (!complete) trial_.abort();
    phase_ = complete ? Phase::Finished : Phase::Aborted;
  }

  bool usablePair() const {
    const auto* low = model_.stats(action_, bin_ - 1);
    const auto* high = model_.stats(action_, bin_);
    uint16_t pulse;
    return model_.predict(action_, (action_ == 1 ? 1 : -1) * (low->mean + high->mean) / 2, pulse) &&
           pulse > BodyModel::pulseMs(bin_ - 1) && pulse < BodyModel::pulseMs(bin_);
  }

  float verticalRate(const Data& data) const {
    return data.gx * axisX_ + data.gy * axisY_ + data.gz * axisZ_;
  }

  bool rangeWindow(uint32_t now, const Data& d) {
    const int32_t skew = int32_t(d.front.at - d.rear.at);
    if (d.front.at == lastFront_ || d.rear.at == lastRear_ || int32_t(d.front.at - stageAt_) <= 0 ||
        int32_t(d.rear.at - stageAt_) <= 0 || skew < -100 || skew > 100 || now - d.imuAt > 45)
      return false;
    lastFront_ = d.front.at;
    lastRear_ = d.rear.at;
    const float gravity = std::sqrt(d.ax * d.ax + d.ay * d.ay + d.az * d.az);
    if (gravity < .94f || gravity > 1.06f || !std::isfinite(gravity)) {
      count_ = 0;
      return false;
    }
    if (phase_ == Phase::Baseline && count_ == 0) {
      // The stationary gravity vector eliminates an assumed board mounting orientation.
      axisX_ = d.ax / gravity;
      axisY_ = d.ay / gravity;
      axisZ_ = d.az / gravity;
    }
    const float rate = verticalRate(d);
    if (!model_.stationaryYawRate(rate - (phase_ == Phase::Settling ? bias_ : 0))) {
      count_ = 0;
      return false;
    }
    const unsigned i = count_++ % window_.frontMm.size();
    window_.frontMm[i] = d.front.mm;
    window_.rearMm[i] = d.rear.mm;
    rates_[i] = rate;
    return count_ >= window_.frontMm.size();
  }

  bool stationaryWindow() const {
    return model_.stationaryRangeWindow(window_);
  }

  void press(uint32_t now, Gate& gate, const Data& d) {
    bias_ = 0;
    for (float rate : rates_) bias_ += rate / rates_.size();
    if (!trial_.begin(action_, bin_, now, window_, true, bias_, verticalRate(d)) ||
        !gate.calibrationPulse(action_, BodyModel::pulseMs(bin_), now, d)) {
      finish(gate, now, false, "pulse_blocked");
      return;
    }
    lastImuAt_ = now;
    phase_ = Phase::Pressed;
  }
};
