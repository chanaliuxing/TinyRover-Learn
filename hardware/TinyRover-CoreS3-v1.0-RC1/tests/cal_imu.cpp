#include "../firmware/cores3/TinyRover/BodyCalibration.h"
#include <cassert>

// No hardware. Simulate a 60 ms UI stall and an independent 15 ms gyro.
static void simulate(int action, unsigned gap) {
  BodyModel model({8, 12, 5, 4, 2, 3, 10, 4, 2500});
  assert(model.enable(action, BodyModel::Axis::Distance, action == 1 ? 1 : -1));
  BodyCalibration cal(model);
  Gate gate;
  Data d;
  d.ok = true;
  d.az = 1;
  for (unsigned t = 1000; t <= 1350; t += 70) {
    gate.beat(t);
    d.front = d.rear = Distance(600,t);
    d.imuAt = t;
    if (t == 1000) assert(cal.start(action,t,gate,d));
    cal.step(t,true,gate,d);
  }
  assert(gate.moving == action);
  for (unsigned dt = gap; dt <= 60; dt += 15) {
    d.imuAt = 1350 + dt;
    cal.observeImu(d);
    cal.observeImu(d); // Same point from both producers must be ignored.
  }
  d.imuAt = 1410;
  cal.step(1410,true,gate,d);
  assert(cal.active() == (gap <= 45));
  if (gap > 45) assert(!gate.moving);
  cal.step(1411,false,gate,d);
  assert(!gate.moving && !cal.active());
}
int main() {
  for (int action : {1,2})
    for (unsigned gap : {15,45,46,60}) simulate(action,gap);
}
