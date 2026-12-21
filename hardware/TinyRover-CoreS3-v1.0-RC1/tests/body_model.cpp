#include "../firmware/cores3/TinyRover/BodyModel.h"
#include <cassert>
#include <limits>

using Axis = BodyModel::Axis;
using Sample = BodyModel::Sample;

static BodyModel::RangeWindow window(int front, int rear) {
  return {{{front + 1, front - 1, front, front + 2, front - 2}},
          {{rear - 1, rear + 1, rear + 2, rear - 2, rear}}};
}

int main() {
  const BodyModel::Limits limits{8, 12, 5, 4, 2, 3, 10, 4, 2500};
  BodyModel model(limits);
  constexpr uint8_t forward = 1, reverse = 2, left = 3;
  const auto initial = window(600, 600);
  uint16_t pulse = 0;

  assert(!model.predict(forward, 30, pulse));
  assert(!model.enable(forward, Axis::Yaw, 1));
  assert(model.enable(forward, Axis::Distance, 1));
  assert(model.enable(reverse, Axis::Distance, -1));
  assert(model.observeStraight(forward, 0, initial, window(560, 640), 0, 310, false) == Sample::Rejected);
  assert(model.observeStraight(forward, 0, initial, window(560, 617), 0, 310, true) == Sample::Rejected);
  assert(model.observeStraight(forward, 0, initial, window(560, 640), 5, 310, true) == Sample::Rejected);
  auto invalid = window(560, 640);
  invalid.rearMm[2] = -1;
  assert(model.observeStraight(forward, 0, initial, invalid, 0, 310, true) == Sample::Rejected);
  assert(model.stats(forward, 0)->attempts == 0);
  for (int i = 0; i < 4; ++i)
    assert(model.observeStraight(forward, 0, initial, window(560, 640), 0, 310, true) == Sample::Moved);
  assert(!model.predict(forward, 40, pulse));
  assert(model.observeStraight(forward, 0, initial, initial, 0, 200, true) == Sample::NoStart);
  assert(model.stats(forward, 0)->moved == 4 && model.stats(forward, 0)->attempts == 5);
  assert(model.predict(forward, 40, pulse) && pulse == 50);
  assert(!model.predict(forward, 39, pulse));
  assert(!model.predict(forward, 70, pulse));

  for (int i = 0; i < 5; ++i) {
    assert(model.observeStraight(forward, 1, initial, window(540, 660), 0, 370, true) == Sample::Moved);
    assert(model.observeStraight(reverse, 0, initial, window(630, 570), 0, 300, true) == Sample::Moved);
    assert(model.observeStraight(reverse, 2, initial, window(670, 530), 0, 500, true) == Sample::Moved);
  }
  assert(model.predict(forward, 50, pulse) && pulse == 63);
  assert(model.stats(forward, 1)->meanSettleMs == 370);
  assert(model.predict(reverse, -30, pulse) && pulse == 50);
  assert(!model.predict(reverse, -50, pulse));  // An uncalibrated duration lies between the bins.
  assert(!model.predict(reverse, 30, pulse));
  for (int i = 0; i < 5; ++i)
    assert(model.observeStraight(forward, 2, initial, window(555, 645), 0, 370, true) == Sample::Moved);
  assert(!model.predict(forward, 50, pulse));  // Pause on inconsistent successive bins.

  assert(model.enable(left, Axis::Yaw, 1));
  BodyYawTrace trace(2, 25);
  assert(trace.add(100, 2) && trace.add(113, 102) && trace.add(137, 102) && trace.add(150, 2));
  float yaw = 0, stoppedRate = 0;
  assert(trace.result(yaw, stoppedRate) && std::fabs(yaw - 3.7f) < 0.001f);
  assert(model.observeTurn(left, 0, 20, 320, false, 0) == Sample::Rejected);
  assert(model.observeTurn(left, 0, 20, 320, true, 10) == Sample::Rejected);
  for (int i = 0; i < 5; ++i) {
    assert(model.observeTurn(left, 0, 20, 320, true, stoppedRate) == Sample::Moved);
    assert(model.observeTurn(left, 1, 40, 340, true, stoppedRate) == Sample::Moved);
  }
  assert(model.predict(left, 30, pulse) && pulse == 63);
  assert(!model.predict(left, 45, pulse));
  BodyYawTrace broken(0, 25);
  assert(broken.add(20, 5) && !broken.add(60, 10) && !broken.add(70, 0));
  assert(!broken.result(yaw, stoppedRate));
  BodyYawTrace malformed(0, 25);
  assert(!malformed.add(0, std::numeric_limits<float>::quiet_NaN()));
  model.reset();
  assert(!model.predict(left, 30, pulse) && model.stats(left, 0)->attempts == 0);

  BodyTrial trial(model, {8, 40, 160, 25});
  using Phase = BodyTrial::Phase;
  assert(!trial.begin(forward, 0, 100, initial, false, 2, 2));
  assert(trial.begin(forward, 0, 100, initial, true, 2, 2));
  for (uint32_t t = 110; t <= 150; t += 10) trial.gyro(t, 2);
  trial.released(151, true);
  assert(trial.phase() == Phase::Settling);
  trial.gyro(160, 2);
  assert(trial.finish(160, true, true, window(560, 640), true) == Sample::Rejected);
  for (uint32_t t = 170; t <= 200; t += 10) trial.gyro(t, 2);
  assert(trial.finish(200, true, false, window(560, 640), true) == Sample::Rejected);
  assert(trial.finish(200, true, true, window(560, 640), true) == Sample::Moved);
  assert(trial.phase() == Phase::Finished);
  assert(trial.finish(200, true, true, window(560, 640), true) == Sample::Rejected);
  assert(model.stats(forward, 0)->attempts == 1);

  assert(trial.begin(forward, 0, 300, initial, true, 2, 2));
  trial.tick(310, false);
  trial.released(350, true);
  assert(trial.phase() == Phase::Aborted);
  assert(trial.begin(forward, 0, 400, initial, true, 2, 2));
  trial.released(450, false);
  assert(trial.phase() == Phase::Aborted);
  assert(trial.begin(forward, 0, 500, initial, true, 2, 2));
  trial.tick(526, true);
  assert(trial.phase() == Phase::Aborted);
  assert(trial.begin(forward, 0, 600, initial, true, 2, 2));
  for (uint32_t t = 610; t <= 650; t += 10) trial.gyro(t, 2);
  trial.released(650, true);
  for (uint32_t t = 660; t <= 810; t += 10) trial.gyro(t, 2);
  trial.tick(811, true);
  assert(trial.phase() == Phase::Aborted && model.stats(forward, 0)->attempts == 1);
}
