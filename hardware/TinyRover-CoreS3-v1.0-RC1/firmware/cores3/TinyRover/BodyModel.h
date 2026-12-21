#pragma once

#include <algorithm>
#include <array>
#include <cmath>
#include <stdint.h>

// Measurement and prediction only. Relay ownership and expiry stay with Gate.
class BodyModel {
 public:
  enum class Axis : uint8_t { None, Distance, Yaw };
  enum class Sample : uint8_t { Rejected, NoStart, Moved };
  struct Limits {
    float stationaryRangeSpreadMm, maxRangeDisagreementMm, distanceNoiseMm, maxStraightYawDeg;
    float yawNoiseDeg, stationaryYawRateDps, maxDistanceStddevMm, maxYawStddevDeg;
    uint32_t maxSettleMs;
  };
  struct RangeWindow {
    std::array<int, 5> frontMm, rearMm;
  };
  struct Bin {
    uint32_t attempts = 0, moved = 0;
    float mean = 0, sampleMean = 0, squaredDeviation = 0, meanSettleMs = 0;

    float stddev() const { return moved > 1 ? std::sqrt(squaredDeviation / (moved - 1)) : 0; }
  };
  static constexpr unsigned binCount = 6;
  static uint16_t pulseMs(unsigned bin) {
    constexpr uint16_t times[binCount] = {50, 75, 100, 125, 150, 180};
    return bin < binCount ? times[bin] : 0;
  }

  struct Snapshot {
    uint32_t format = 1, profile = 0;
    std::array<int8_t, 9> signs{};
    std::array<std::array<Bin, binCount>, 9> bins{};
  };

  explicit BodyModel(const Limits& limits) : limits_(limits) {}

  // Wire action IDs follow Gate. For a turning combination, sign is the verified body yaw sign.
  bool enable(uint8_t action, Axis axis, int8_t sign) {
    if (action == 0 || action >= actions_.size() || (sign != -1 && sign != 1)) return false;
    if (action <= 2 ? (axis != Axis::Distance || sign != (action == 1 ? 1 : -1))
                    : axis != Axis::Yaw) return false;
    auto& entry = actions_[action];
    if (entry.axis != axis || entry.sign != sign) entry = Action{};
    entry.axis = axis;
    entry.sign = sign;
    return true;
  }

  void reset() {
    for (auto& action : actions_) action.bins = {};
  }

  Snapshot snapshot(uint32_t profile) const {
    Snapshot out{};
    out.profile = profile;
    for (unsigned i = 0; i < actions_.size(); ++i) {
      out.signs[i] = actions_[i].sign;
      out.bins[i] = actions_[i].bins;
    }
    return out;
  }

  bool restore(const Snapshot& in, uint32_t profile) {
    if (!profile || in.format != 1 || in.profile != profile) return false;
    for (unsigned i = 0; i < actions_.size(); ++i) {
      if (in.signs[i] != actions_[i].sign) return false;
      for (const auto& bin : in.bins[i]) {
        if (bin.moved > bin.attempts || (!in.signs[i] && bin.attempts) ||
            !std::isfinite(bin.squaredDeviation) || bin.squaredDeviation < 0 ||
            (bin.moved ? (!positive(bin.mean) || !positive(bin.sampleMean) ||
                          !positive(bin.meanSettleMs) || bin.meanSettleMs > limits_.maxSettleMs)
                       : (bin.mean || bin.sampleMean || bin.meanSettleMs || bin.squaredDeviation)))
          return false;
      }
    }
    for (unsigned i = 0; i < actions_.size(); ++i) actions_[i].bins = in.bins[i];
    return true;
  }

  Sample observeStraight(uint8_t action, unsigned bin, const RangeWindow& before,
                         const RangeWindow& after, float yawDeg, uint32_t settleMs,
                         bool referenceConfirmed) {
    float distance;
    if (!straight(before, after, yawDeg, referenceConfirmed, distance)) return Sample::Rejected;
    return observe(action, bin, Axis::Distance, distance, limits_.distanceNoiseMm, settleMs);
  }

  Sample feedbackStraight(uint8_t action, uint32_t elapsedMs, const RangeWindow& before,
                          const RangeWindow& after, float yawDeg, uint32_t settleMs,
                          bool referenceConfirmed) {
    float distance;
    if (!straight(before, after, yawDeg, referenceConfirmed, distance)) return Sample::Rejected;
    return feedback(action, elapsedMs, Axis::Distance, distance, limits_.distanceNoiseMm, settleMs);
  }

  // A yaw trace is projected onto the configured signed body-vertical axis before integration.
  Sample observeTurn(uint8_t action, unsigned bin, float yawDeg, uint32_t settleMs,
                     bool traceValid, float stoppedYawRateDps) {
    if (!traceValid || !stationaryYawRate(stoppedYawRateDps)) return Sample::Rejected;
    return observe(action, bin, Axis::Yaw, yawDeg, limits_.yawNoiseDeg, settleMs);
  }

  Sample feedbackTurn(uint8_t action, uint32_t elapsedMs, float yawDeg, uint32_t settleMs,
                      bool traceValid, float stoppedYawRateDps) {
    if (!traceValid || !stationaryYawRate(stoppedYawRateDps)) return Sample::Rejected;
    return feedback(action, elapsedMs, Axis::Yaw, yawDeg, limits_.yawNoiseDeg, settleMs);
  }

  bool stationaryYawRate(float rate) const {
    return std::isfinite(rate) && positive(limits_.stationaryYawRateDps) &&
           std::fabs(rate) <= limits_.stationaryYawRateDps;
  }

  bool stationaryRangeWindow(const RangeWindow& window) const {
    int value;
    return median(window.frontMm, value) && median(window.rearMm, value);
  }

  const Bin* stats(uint8_t action, unsigned bin) const {
    if (axis(action) == Axis::None || bin >= binCount) return nullptr;
    return &actions_[action].bins[bin];
  }

  Axis axis(uint8_t action) const {
    return action < actions_.size() ? actions_[action].axis : Axis::None;
  }

  // The requested target and the measurement use the same signed axis. Return only a recommendation.
  bool predict(uint8_t action, float target, uint16_t& durationMs) const {
    if (action == 0 || action >= actions_.size() || !std::isfinite(target)) return false;
    const auto& entry = actions_[action];
    const float requested = target * entry.sign;
    unsigned matches = 0;
    float suggestion = 0;
    for (unsigned i = 0; i < binCount; ++i) {
      const auto& low = entry.bins[i];
      if (!trusted(entry.axis, low)) continue;
      if (requested == low.mean) {
        ++matches;
        suggestion = pulseMs(i);
      }
      if (i + 1 == binCount) continue;
      const auto& high = entry.bins[i + 1];
      if (!trusted(entry.axis, high)) continue;
      if (high.mean <= low.mean) return false;
      if (requested > low.mean && requested < high.mean &&
          high.mean - low.mean > low.stddev() + high.stddev()) {
        ++matches;
        suggestion = pulseMs(i) + (pulseMs(i + 1) - pulseMs(i)) *
                     (requested - low.mean) / (high.mean - low.mean);
      }
    }
    if (matches != 1) return false;
    durationMs = uint16_t(std::lround(suggestion));
    return true;
  }

 private:
  struct Action {
    Axis axis = Axis::None;
    int8_t sign = 0;
    std::array<Bin, binCount> bins{};
  };
  Limits limits_;
  std::array<Action, 9> actions_{};
  static constexpr float emaAlpha = 0.2f;

  static bool positive(float value) { return std::isfinite(value) && value > 0; }

  bool median(std::array<int, 5> values, int& result) const {
    if (!positive(limits_.stationaryRangeSpreadMm)) return false;
    std::sort(values.begin(), values.end());
    if (values.front() <= 0 || float(values.back()) - values.front() > limits_.stationaryRangeSpreadMm)
      return false;
    result = values[2];
    return true;
  }

  bool straight(const RangeWindow& before, const RangeWindow& after, float yawDeg,
                bool referenceConfirmed, float& distance) const {
    if (!referenceConfirmed || !std::isfinite(yawDeg) || !positive(limits_.maxStraightYawDeg) ||
        std::fabs(yawDeg) > limits_.maxStraightYawDeg || !positive(limits_.maxRangeDisagreementMm))
      return false;
    int frontStart, rearStart, frontEnd, rearEnd;
    if (!median(before.frontMm, frontStart) || !median(before.rearMm, rearStart) ||
        !median(after.frontMm, frontEnd) || !median(after.rearMm, rearEnd)) return false;
    const float a = float(frontStart) - frontEnd;
    const float b = float(rearEnd) - rearStart;
    if (std::fabs(a - b) > limits_.maxRangeDisagreementMm) return false;
    distance = (a + b) / 2;
    return true;
  }

  Sample observe(uint8_t action, unsigned bin, Axis axis, float observed, float noise,
                 uint32_t settleMs) {
    if (action == 0 || action >= actions_.size() || bin >= binCount || !std::isfinite(observed) ||
        !positive(noise) || settleMs == 0 || settleMs > limits_.maxSettleMs) return Sample::Rejected;
    auto& entry = actions_[action];
    if (entry.axis != axis) return Sample::Rejected;
    const float amount = observed * entry.sign;
    auto& stats = entry.bins[bin];
    if (amount < -noise || stats.attempts == UINT32_MAX) return Sample::Rejected;
    ++stats.attempts;
    if (amount <= noise) return Sample::NoStart;
    ++stats.moved;
    stats.mean = stats.moved == 1 ? amount : stats.mean + emaAlpha * (amount - stats.mean);
    const float delta = amount - stats.sampleMean;
    stats.sampleMean += delta / stats.moved;
    stats.squaredDeviation += delta * (amount - stats.sampleMean);
    stats.meanSettleMs += (float(settleMs) - stats.meanSettleMs) / stats.moved;
    return Sample::Moved;
  }

  Sample feedback(uint8_t action, uint32_t elapsedMs, Axis axis, float observed, float noise,
                  uint32_t settleMs) {
    if (this->axis(action) != axis || !positive(noise) || !std::isfinite(observed) ||
        settleMs == 0 || settleMs > limits_.maxSettleMs) return Sample::Rejected;
    auto& entry = actions_[action];
    for (unsigned i = 0; i < binCount; ++i) {
      if (elapsedMs == pulseMs(i)) {
        if (!trusted(axis, entry.bins[i])) return Sample::Rejected;
        return observe(action, i, axis, observed, noise, settleMs);
      }
      if (i + 1 == binCount || elapsedMs <= pulseMs(i) || elapsedMs >= pulseMs(i + 1)) continue;
      auto& low = entry.bins[i];
      auto& high = entry.bins[i + 1];
      if (!trusted(axis, low) || !trusted(axis, high) ||
          high.mean - low.mean <= low.stddev() + high.stddev()) return Sample::Rejected;
      const float amount = observed * entry.sign;
      if (amount < -noise) return Sample::Rejected;
      if (amount <= noise) return Sample::NoStart;
      const float fraction = float(elapsedMs - pulseMs(i)) / (pulseMs(i + 1) - pulseMs(i));
      const float expected = low.mean + fraction * (high.mean - low.mean);
      const float delta = emaAlpha * (amount - expected);
      const float adjustedLow = low.mean + delta, adjustedHigh = high.mean + delta;
      if (!positive(adjustedLow) || !positive(adjustedHigh) ||
          (i && trusted(axis, entry.bins[i - 1]) && adjustedLow <= entry.bins[i - 1].mean) ||
          (i + 2 < binCount && trusted(axis, entry.bins[i + 2]) &&
           adjustedHigh >= entry.bins[i + 2].mean)) return Sample::Rejected;
      low.mean = adjustedLow;
      high.mean = adjustedHigh;
      return Sample::Moved;
    }
    return Sample::Rejected;
  }

  bool trusted(Axis axis, const Bin& stats) const {
    const float limit = axis == Axis::Distance ? limits_.maxDistanceStddevMm : limits_.maxYawStddevDeg;
    return axis != Axis::None && positive(limit) && stats.attempts >= 5 &&
           uint64_t(stats.moved) * 5 >= uint64_t(stats.attempts) * 4 &&
           std::isfinite(stats.mean) && stats.stddev() <= limit;
  }
};

class BodyYawTrace {
 public:
  BodyYawTrace(float zeroBiasDps, uint32_t maxGapMs) : bias_(zeroBiasDps), maxGapMs_(maxGapMs) {}

  bool add(uint32_t atMs, float verticalRateDps) {
    if (failed_) return false;
    const float rate = verticalRateDps - bias_;
    const uint32_t dt = atMs - lastAt_;
    if (!std::isfinite(rate) || maxGapMs_ == 0 || (count_ && (dt == 0 || dt > maxGapMs_))) {
      failed_ = true;
      return false;
    }
    if (count_) yaw_ += (lastRate_ + rate) * 0.5f * (float(dt) / 1000);
    if (!std::isfinite(yaw_)) {
      failed_ = true;
      return false;
    }
    lastRate_ = rate;
    lastAt_ = atMs;
    ++count_;
    return true;
  }

  bool result(float& degrees, float& stoppedRateDps) const {
    if (failed_ || count_ < 2) return false;
    degrees = yaw_;
    stoppedRateDps = lastRate_;
    return true;
  }

 private:
  float bias_, lastRate_ = 0, yaw_ = 0;
  uint32_t maxGapMs_, lastAt_ = 0, count_ = 0;
  bool failed_ = false;
};

// Observes an independently timed pulse. Only Gate may drive or release relays.
class BodyTrial {
 public:
  enum class Phase : uint8_t { Idle, Pressed, Settling, Finished, Aborted };
  struct Timing {
    uint32_t maxPulseOverrunMs, minSettleMs, maxSettleMs, maxGyroGapMs;
  };

  BodyTrial(BodyModel& model, const Timing& timing) : model_(model), timing_(timing) {}

  bool begin(uint8_t action, unsigned bin, uint32_t pressedAt, const BodyModel::RangeWindow& before,
             bool referenceConfirmed, float gyroZeroBiasDps, float firstVerticalRateDps) {
    if (!model_.stats(action, bin) ||
        !beginPulse(action, BodyModel::pulseMs(bin), pressedAt, before, referenceConfirmed,
                    gyroZeroBiasDps, firstVerticalRateDps)) return false;
    bin_ = bin;
    predicted_ = false;
    return true;
  }

  bool beginPrediction(uint8_t action, float target, uint32_t pressedAt,
                       const BodyModel::RangeWindow& before, bool referenceConfirmed,
                       float gyroZeroBiasDps, float firstVerticalRateDps, uint16_t& durationMs) {
    uint16_t suggested;
    if (!model_.predict(action, target, suggested) ||
        !beginPulse(action, suggested, pressedAt, before, referenceConfirmed,
                    gyroZeroBiasDps, firstVerticalRateDps)) return false;
    predicted_ = true;
    durationMs = suggested;
    return true;
  }

  void tick(uint32_t now, bool interlocksClear) {
    if ((phase_ == Phase::Pressed || phase_ == Phase::Settling) &&
        (!interlocksClear || now - lastGyroAt_ > timing_.maxGyroGapMs ||
         (phase_ == Phase::Pressed && now - pressedAt_ > pulseDeadline()) ||
         (phase_ == Phase::Settling && now - releasedAt_ > timing_.maxSettleMs))) abort();
  }

  void gyro(uint32_t at, float verticalRateDps) {
    if (phase_ != Phase::Pressed && phase_ != Phase::Settling) return;
    if (!yaw_.add(at, verticalRateDps)) abort();
    else lastGyroAt_ = at;
  }

  void released(uint32_t at, bool pulseCompleted) {
    if (phase_ != Phase::Pressed) return;
    const uint32_t duration = at - pressedAt_;
    if (!pulseCompleted || duration < plannedMs_ || duration > pulseDeadline()) {
      abort();
      return;
    }
    releasedAt_ = at;
    phase_ = Phase::Settling;
  }

  BodyModel::Sample finish(uint32_t now, bool interlocksClear, bool settled,
                           const BodyModel::RangeWindow& after, bool referenceConfirmed) {
    tick(now, interlocksClear);
    if (phase_ != Phase::Settling || !settled || now - releasedAt_ < timing_.minSettleMs)
      return BodyModel::Sample::Rejected;
    float degrees, stoppedRate;
    if (!yaw_.result(degrees, stoppedRate)) {
      abort();
      return BodyModel::Sample::Rejected;
    }
    if (!model_.stationaryYawRate(stoppedRate)) return BodyModel::Sample::Rejected;
    const uint32_t settle = now - releasedAt_;
    const uint32_t elapsed = releasedAt_ - pressedAt_;
    BodyModel::Sample outcome;
    if (model_.axis(action_) == BodyModel::Axis::Distance) {
      outcome = predicted_ ? model_.feedbackStraight(action_, elapsed, before_, after, degrees,
                                                      settle, referenceConfirmed)
                           : model_.observeStraight(action_, bin_, before_, after, degrees,
                                                    settle, referenceConfirmed);
    } else {
      outcome = predicted_ ? model_.feedbackTurn(action_, elapsed, degrees, settle, true, stoppedRate)
                           : model_.observeTurn(action_, bin_, degrees, settle, true, stoppedRate);
    }
    phase_ = outcome == BodyModel::Sample::Rejected ? Phase::Aborted : Phase::Finished;
    return outcome;
  }

  void abort() { phase_ = Phase::Aborted; }
  Phase phase() const { return phase_; }

 private:
  bool beginPulse(uint8_t action, uint16_t durationMs, uint32_t pressedAt,
                  const BodyModel::RangeWindow& before, bool referenceConfirmed,
                  float gyroZeroBiasDps, float firstVerticalRateDps) {
    if (phase_ == Phase::Pressed || phase_ == Phase::Settling) return false;
    if (timing_.maxGyroGapMs == 0 || timing_.minSettleMs == 0 ||
        timing_.maxSettleMs < timing_.minSettleMs ||
        (model_.axis(action) == BodyModel::Axis::Distance && !referenceConfirmed)) return false;
    yaw_ = BodyYawTrace(gyroZeroBiasDps, timing_.maxGyroGapMs);
    if (!yaw_.add(pressedAt, firstVerticalRateDps)) return false;
    action_ = action;
    plannedMs_ = durationMs;
    pressedAt_ = pressedAt;
    lastGyroAt_ = pressedAt;
    before_ = before;
    phase_ = Phase::Pressed;
    return true;
  }

  uint64_t pulseDeadline() const { return uint64_t(plannedMs_) + timing_.maxPulseOverrunMs; }

  BodyModel& model_;
  Timing timing_;
  Phase phase_ = Phase::Idle;
  BodyYawTrace yaw_{0, 0};
  BodyModel::RangeWindow before_{};
  uint32_t pressedAt_ = 0, releasedAt_ = 0, lastGyroAt_ = 0;
  unsigned bin_ = 0;
  uint16_t plannedMs_ = 0;
  uint8_t action_ = 0;
  bool predicted_ = false;
};
