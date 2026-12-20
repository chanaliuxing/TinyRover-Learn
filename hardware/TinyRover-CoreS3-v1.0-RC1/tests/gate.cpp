#include "../firmware/cores3/TinyRover/Gate.h"
#include <cassert>
#include <string>
int main() {
  assert(actionOf("FL") == 5 && actionOf("X") == -1);
  Gate g;
  Data d;
  d.ok = true;
  d.front = Distance(600, 100);
  d.rear = Distance(610, 100);
  d.imuAt = 100;
  auto send = [&](int a, uint32_t now = 110, unsigned ms = 120) {
    return std::string(g.fireRemote(g.arm, 3, a, ms, 280, now, d));
  };
  auto ready = [&]() {
    g = Gate();
    g.beat(100);
    assert(g.authorize(REMOTE, 100, d));
    g.observe(3, 100, g.arm);
  };
  assert(send(1) == "locked");
  assert(!g.authorize(REMOTE, 100, d));
  for (int i = 1; i <= 8; i++) {
    ready();
    assert((bits[i] & 3) != 3 && (bits[i] & 12) != 12);
    assert(send(i) == "accepted");
    assert(send(i) == "busy");
    d.imuAt = 220;
    g.tick(229, d);
    assert(g.moving == i);
    g.tick(230, d);
    assert(g.moving == 0);
    d.imuAt = 430;
    g.beat(300);
    assert(send(i, 430) == "stale");
    d.imuAt = 100;
  }
  ready();
  g.observe(3, 100, g.arm - 1);
  assert(send(1) == "stale");
  ready();
  assert(send(1, 110, 181) == "invalid");
  assert(send(-1) == "invalid");
  ready();
  d.front.mm = -1;
  assert(send(1) == "front_unknown");
  d.front.mm = 349;
  ready();
  assert(send(6) == "front_close");
  d.front.mm = 350;
  ready();
  d.sonar = Distance(230, 100);
  assert(send(5) == "front_close");
  d.sonar = Distance();
  ready();
  d.rear.mm = 299;
  assert(send(7) == "rear_close");
  d.rear.mm = -1;
  ready();
  assert(send(8) == "rear_unknown");
  ready();
  assert(send(1) == "accepted");
  d.front.mm = 140;
  g.tick(123, d);
  assert(!g.moving && g.mode == LOCK);
  d.front.mm = 600;
  ready();
  assert(send(1) == "accepted");
  d.hit = true;
  g.tick(130, d);
  assert(!g.moving && g.mode == LOCK);
  d.hit = false;
  ready();
  assert(send(1) == "accepted");
  d.tilt = true;
  g.tick(111, d);
  assert(!g.moving && g.mode == LOCK);
  d.tilt = false;
  ready();
  g.tick(220, d);
  assert(!g.moving && g.mode == LOCK);
  ready();
  d.imuAt = 350;
  g.observe(3, 320, g.arm);
  d.front.at = 350;
  assert(send(1, 350) == "accepted");
  g.tick(400, d);
  assert(!g.moving && !g.linked && g.mode == LOCK);
  g.beat(410);
  assert(send(1, 415) == "locked");
  g.reset(416);
  assert(!g.linked);
  assert(g.authorize(LOCAL, 650, d));
  g.tick(10650, d);
  assert(g.mode == LOCAL && !g.moving);
  assert(send(1, 10650) == "locked");
  const auto previousPulses = g.number;
  for (uint32_t now = 10650; now <= 15650; now += 40) {
    g.holdLocal(actionOf("FL"), now, d);
    assert(g.moving == actionOf("FL") && g.number == previousPulses + 1);
  }
  g.reset(15651);
  assert(g.mode == LOCAL && !g.linked && g.moving == actionOf("FL"));
  g.holdLocal(0, 15652, d);
  assert(g.mode == LOCAL && !g.moving && g.duration == 5002);
  g.holdLocal(actionOf("BR"), 15852, d);
  assert(g.moving == actionOf("BR"));
  g.tick(15852 + Gate::localTouchTimeout - 1, d);
  assert(g.moving == actionOf("BR"));
  g.tick(15852 + Gate::localTouchTimeout, d);
  assert(g.mode == LOCK && !g.moving && std::string(g.why) == "touch_timeout");
  g.holdLocal(1, 16172, d);
  assert(!g.moving);
  assert(g.authorize(LOCAL, 16173, d));
  g.holdLocal(actionOf("F"), 16173, d);
  assert(g.moving == actionOf("F"));
  g.stop(16174, "stop");
  assert(g.mode == LOCK && !g.moving);
  d.imuAt = 100;
  ready();
  for (uint32_t now = 200; now <= 60100; now += 100) {
    d.imuAt = now;
    g.beat(now);
    g.tick(now, d);
    assert(g.mode == REMOTE);
  }
  g.observe(3, 60100, g.arm);
  assert(send(4, 60100) == "accepted");
  g.stop(60120, "stop");
  assert(send(4, 60121) == "locked");
  g = Gate();
  d.imuAt = 0xfffffff0U;
  g.beat(d.imuAt);
  g.authorize(REMOTE, d.imuAt, d);
  g.observe(3, d.imuAt, g.arm);
  assert(send(4, 25) == "accepted");
  g.tick(150, d);
  assert(!g.moving);
}
