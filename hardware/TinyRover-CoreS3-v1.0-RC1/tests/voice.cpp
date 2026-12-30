#include "../firmware/cores3/TinyRover/VoiceCore.h"
#include "../firmware/cores3/TinyRover/PanelPower.h"
#include <cassert>
#include <thread>
#include <vector>
using namespace voice;
struct Screen {
  int parts = 0;
  uint16_t ink = 0;
  void fillRect(int x, int y, int w, int h, uint16_t c) {
    assert(x >= 240 && x + w <= 261 && y >= 0 && y + h <= 22);     // clear of the status and of CAL/BACK
    assert(!parts++ || c == ink);
    ink = c;
  }
};

// One owner of the retry plan at any time: the audio task asks and may take its wish back,
// the worker either gets the whole call or nothing. plan stands for retry, which is not atomic.
static void dialTest() {
  Dial dial;
  std::atomic<bool> started{false};
  assert(!dial.take(started) && !started && dial.idle(started));
  dial.ask();
  assert(dial.pending() && !dial.idle(started));      // a picture is on: the wish stays, once
  assert(dial.withdrawn(started) && !dial.take(started) && !started);
  dial.ask();
  assert(dial.take(started) && started && !dial.pending() && !dial.idle(started));
  assert(!dial.withdrawn(started) && !dial.take(started));   // started is false again after a lost wish only
  started = false;

  std::atomic<bool> stop{false};
  std::atomic<int> owners{0};
  std::atomic<unsigned> calls{0};
  unsigned plan = 0, taken = 0;
  std::thread worker([&]() {
    while (!stop) {
      if (!dial.take(started)) { std::this_thread::yield(); continue; }
      assert(!owners.fetch_add(1));
      ++plan; ++calls;
      owners.fetch_sub(1);
      started = false;
    }
  });
  for (unsigned n = 0; calls < 2000 || taken < 2000; ++n) {
    if (dial.idle(started)) {
      assert(!owners.fetch_add(1));
      ++plan;
      owners.fetch_sub(1);
      dial.ask();
    } else if (n % 3 == 0 && dial.withdrawn(started)) {
      assert(!owners.fetch_add(1));
      ++plan; ++taken;
      owners.fetch_sub(1);
    }
  }
  stop = true;
  worker.join();
  assert(plan >= 4000);
}

static void closeTest() {
  SocketClose watch;
  uint32_t now = 0xffffff00u;
  auto clock = [&]() { return now; };
  int calls = 0;
  // Read from the independent observer while the fake SDK is inside each call.
  watch.run(true, clock, [&]() {
    assert(++calls == 1);
    now += 4999;
    assert(watch.overdue(clock) == SocketClose::idle);
    ++now;
    assert(watch.overdue(clock) == SocketClose::stopping);
  }, [&]() {
    assert(++calls == 2 && watch.overdue(clock) == SocketClose::idle);
    now += 200;
  }, [&]() {
    assert(++calls == 3 && watch.overdue(clock) == SocketClose::idle);
    now += 5000;
    assert(watch.overdue(clock) == SocketClose::destroying);
  });
  assert(calls == 3 && watch.overdue(clock) == SocketClose::idle);
  watch.run(false, clock, []() { assert(false); }, []() { assert(false); }, [&]() { ++calls; });
  assert(calls == 4 && watch.overdue(clock) == SocketClose::idle);
  // Host-only escape from a fake SDK call with no normal return. No
  // cleanup after that call or duplicate SDK operation may be inferred.
  struct Stuck {};
  for (bool stop : {false, true}) {
    SocketClose hung;
    int entered = 0;
    auto stall = [&]() { ++entered; throw Stuck{}; };
    try {
      hung.run(stop, clock, stall, []() { assert(false); }, stall);
      assert(false);
    } catch (const Stuck&) {}
    for (int j = 0; j < 100; ++j) {
      now += 60000;
      assert(hung.overdue(clock) == (stop ? SocketClose::stopping : SocketClose::destroying));
      assert(entered == 1);
    }
  }
}

static void orderTest() {
  assert(mayCall(true, false, false));
  assert(!mayCall(false, false, false) && !mayCall(true, true, false) && !mayCall(true, false, true));
  assert(mayListenAgain(true, false) && !mayListenAgain(true, true) && !mayListenAgain(false, false));
  assert(!mustHangUp(true, false) && mustHangUp(false, false) && mustHangUp(true, true));
}

int main() {
  orderTest();
  dialTest();
  closeTest();
  Screen none, grey, red;
  // The model's admission and both floors are unchanged.
  static_assert(roomToStart == 48000 && blockToStart == 12000 && roomToStay == 20000 && networkFloor == 24000);
  static_assert(beforeSocket == 28000 && beforeMic == 32000 && blockForSocket == 2048 && blockForMic == 4096);
  const uint32_t needs[][2] = {{roomToStart, blockToStart}, {beforeMic, blockForMic}, {beforeSocket, blockForSocket}};
  for (auto& n : needs) {
    assert(canAllocate(n[0], n[1], n[0], n[1]));
    assert(!canAllocate(n[0] - 1, n[1], n[0], n[1]) && !canAllocate(n[0], n[1] - 1, n[0], n[1]));
  }
  // V41 on the real car, 2026-12-29: {free, largest piece} at rest, and with its microphone stopped for good.
  assert(canAllocate(41312, 10740, beforeSocket, blockForSocket) && canAllocate(36560, 10740, beforeSocket, blockForSocket));
  Recovery deaf;
  assert(!canAllocate(49248, 10740, beforeMic) && !deaf.ready(0, true, true, 49248, 10740));
  assert(!deaf.ready(4999, true, true, 49248, 10740) && deaf.ready(5000, true, true, 49248, 10740));
  assert(!canAllocate(45000, 25588, roomToStart));
  assert(pressure(30032) == Pressure::normal && pressure(24000) == Pressure::normal);
  assert(pressure(23999) == Pressure::shedNetwork && pressure(20000) == Pressure::shedNetwork);
  assert(pressure(19999) == Pressure::pauseAudio && pressure(13992) == Pressure::pauseAudio);
  // V34 reported 52992 after teardown. Do not resume before the connection
  // is gone, or on a transient rebound, while driving or during a trial.
  Recovery recovery;
  assert(!recovery.ready(0, false, true, 52992, 25588));
  assert(!recovery.ready(6000, true, true, 52992, 25588));
  assert(!recovery.ready(11000, true, false, 52992, 25588));
  assert(!recovery.ready(12000, true, true, 52992, 25588));
  assert(!recovery.ready(17000, true, true, 31999, 25588));
  assert(!recovery.ready(18000, true, true, 52992, blockForMic - 1));
  assert(!recovery.ready(0xffffff00u, true, true, 52992, 25588));
  assert(!recovery.ready(4743, true, true, 52992, 25588));
  assert(recovery.ready(4744, true, true, 52992, 25588));
  Retry plan;
  assert(plan.due(0));
  for (uint32_t wait : {5000, 10000, 20000, 40000, 60000, 60000}) {
    plan.finish(10, false, false);
    assert(!plan.due(wait + 9) && plan.due(wait + 10));
  }
  plan.finish(100, true, false);
  assert(!plan.due(1099) && plan.due(1100));
  plan.finish(0xffffff00u, true, true);  // even after a good handshake
  assert(!plan.due(59743) && plan.due(59744));
  drawMark(none, off);
  drawMark(grey, listening);
  drawMark(red, sending);
  assert(!none.parts && grey.parts && red.parts && grey.ink != red.ink);

  // An ordinary station need not have a router at boot. Never cut a TOP
  // hold short, or bypass the locked trial/OTA path.
  assert(!offlineBoot(5999, false, 0) && offlineBoot(6000, false, 0));
  assert(!offlineBoot(30000, true, 0) && !offlineBoot(6000, false, 2));
  Notice notice;
  PanelIdle idle;
  idle.tick(0, false, false);
  idle.tick(11000, false, notice.visible(11000));
  assert(idle.dark);
  notice.heard(11010);
  idle.tick(11020, true, notice.visible(11020));
  assert(!idle.dark && idle.waking);  // a simultaneous touch cannot start a move
  assert(notice.visible(15009) && !notice.visible(15012));
  notice.heard(0xffffff00u);
  assert(notice.visible(1) && !notice.visible(4000));

  // Offline matches wake the screen alone. A new link drains two pending
  // reads, then needs fresh history. Reconnecting never inherits permission.
  Admission a;
  for (int j = 0; j < 100; ++j) assert(!a.sample() && !a.canCall());
  assert(a.changed(32) && !a.changed(32));
  assert(!a.sample() && !a.sample());
  for (unsigned j = 0; j < Tape::frames; ++j) {
    assert(!a.canCall());
    assert(a.sample());
  }
  assert(a.canCall() && !a.begin(false, true));     // no command substitutes for the name
  assert(a.begin(true, false) && a.begin(false, true));
  assert(a.changed(33) && !a.canCall() && !a.sample());
  for (unsigned j = 0; j < 100; ++j) a.sample();
  assert(a.canCall() && !a.begin(false, true));     // no follow-up inherited in a new connection
  assert(a.begin(true, false));
  a.forget();                                     // motion ends even the current connection's permission
  assert(!a.canCall() && !a.calledHere);
  assert(a.changed(0) && !a.canCall() && !a.sample());

  // Send timeout, full queue, disconnect, serial change and clock wrap.
  Outbox q;
  std::vector<Outbox::Piece> slots(Outbox::slots);
  q.pieces = slots.data();
  q.head = q.tail = 0xfffffffeu;
  assert(!q.put(0, 1, 'K', "abc", 3) && !q.put(1, 1, 'A', "", frameBytes + 1));
  for (unsigned j = 0; j < Outbox::slots; ++j) assert(q.put(7, 0xfffffffeu, 'A', "abc", 3));
  assert(!q.put(7, 2, 'A', "abc", 3));
  auto piece = q.first();
  assert(piece && piece->current(7, 497) && !piece->current(7, 498));
  assert(!piece->current(0, 10) && !piece->current(8, 10));
  q.clear();
  assert(!q.first() && !piece->size && !piece->body[0]);
  assert(q.put(8, 100, 'T', "new", 3) && q.first()->current(8, 100));
  q.pop();
  assert(!q.first());

  // A quiet room sends nothing, a voice opens the gate, 1.5 s of quiet closes it.
  SoundGate g;
  for (int i = 0; i < 200; ++i) assert(g.push(20, false) == SoundGate::quiet);
  assert(g.push(79, false) == SoundGate::quiet && g.push(400, false) == SoundGate::opens);
  for (int i = 0; i < SoundGate::hold - 1; ++i) assert(g.push(20, false) == SoundGate::on);
  assert(g.push(20, false) == SoundGate::closes && g.push(20, false) == SoundGate::quiet);
  const float floor = g.noise;
  assert(g.push(5000, false) == SoundGate::opens);
  for (int i = 0; i < 1000; ++i) assert(g.push(i % 50 ? 5000 : 30, false) == SoundGate::on);
  assert(g.noise < 40 && g.noise >= floor);         // talk with pauses is not learned as the room
  SoundGate fan;                                    // but a fan that starts is, and so is a silent first frame
  for (float first : {60.f, 0.f}) {
    fan = SoundGate();
    fan.push(first, false);
    int sent = 0;
    for (int i = 0; i < 2000; ++i) sent += fan.push(200, false) != SoundGate::quiet;
    assert(sent < SoundGate::block + 2 * SoundGate::hold);
  }
  SoundGate asked;
  assert(asked.push(5, true) == SoundGate::opens && asked.push(5, true) == SoundGate::on);
  asked.shut();                                     // the host has heard enough: quiet from the next frame on
  assert(asked.push(5, false) == SoundGate::quiet);

  // Before the name only this ring knows the sound. Then it goes out in order, 1.5 s back and no more.
  std::vector<int16_t> reel(Tape::frames * frameSamples, 7), one(frameSamples);
  Tape tape;
  tape.data = reel.data();
  tape.wipe();
  assert(!tape.waiting() && !tape.rewind());
  for (int i = 0; i < 5; ++i) { one.assign(frameSamples, int16_t(i)); tape.put(one.data()); }
  assert(tape.rewind() == 5 && tape.waiting() == 5 && tape.at(tape.sent)[0] == 0);
  for (int i = 5; i < 100; ++i) { one.assign(frameSamples, int16_t(i)); tape.put(one.data()); }
  assert(tape.rewind() == Tape::before && tape.at(tape.sent)[0] == 62 && tape.at(tape.sent)[frameSamples - 1] == 62);
  int next = 62, wrote = 100, rounds = 0;
  while (tape.waiting()) {                          // catches up while recording goes on, and is never overrun
    for (uint32_t i = 0; i < Tape::burst && tape.waiting(); ++i) assert(tape.at(tape.sent++)[0] == next++);
    if (!tape.waiting()) break;
    one.assign(frameSamples, int16_t(wrote++));
    tape.put(one.data());
    assert(tape.waiting() < Tape::frames && ++rounds < 24);
  }
  assert(next == wrote);
  tape.wipe();
  for (auto x : reel) assert(!x);
  assert(!tape.waiting());

  // The host opens the microphone only for a while after a call.
  Leave leave;
  assert(!leave.ask(1000));
  leave.call(1000);
  assert(!leave.tooLong(900) && !leave.tooLong(1000 + Leave::most - 1) && leave.tooLong(1001 + Leave::most));
  assert(leave.ask(1000 + Leave::good - 1) && leave.ask(1000 + 2 * Leave::good - 10));    // each answer renews it
  assert(!leave.ask(1000 + 3 * Leave::good));
  leave.call(0xffffff00u);
  assert(leave.ask(200));                           // clock wrap
  leave.expire(201 + Leave::good);
  assert(!leave.at.load());
  leave.end();
  assert(!leave.ask(201) && leave.tooLong(201));
  int16_t flat[4] = {900, 900, 900, 900}, wave[4] = {100, -100, 100, -100};
  assert(level(flat, 4) == 0 && level(wave, 4) == 100 && level(wave, 0) == 0);

  // The ring: order, wrap, full, cancel. A piece that does not fit is refused whole.
  std::vector<int16_t> store(8);
  Speech s;
  int16_t out[8];
  uint8_t six[12] = {1, 0, 2, 0, 3, 0, 4, 0, 5, 0, 0xff, 0xff};
  assert(!s.push(six, 1));
  s.data = store.data();
  s.size = 8;
  assert(s.finished() && s.push(six, 6) && !s.finished() && !s.push(six, 3) && s.ready() == 6);
  assert(s.pop(out, 4) == 4 && out[0] == 1 && out[3] == 4);
  assert(s.push(six, 6) && s.pop(out, 8) == 8 && out[0] == 5 && out[1] == -1 && out[2] == 1 && out[7] == -1);
  s.finish();
  assert(s.finished() && s.pop(out, 8) == 0);
  s.push(six, 3);
  s.cancel();                                       // what came before is gone, what follows is not
  assert(s.push(six, 2) && s.ready() == 2 && s.pop(out, 8) == 2 && out[0] == 1);
  s.head = s.tail = s.cut = s.end = 0xfffffffeu;    // positions wrap
  assert(s.push(six, 5) && s.ready() == 5 && s.pop(out, 8) == 5 && out[4] == 5);
  s.push(six, 5);
  s.drop();
  assert(s.ready() == 0);

  // One device at a time, and no change-over while the car drives.
  Turn t;
  assert(t.want(0, false, false, 0, true, false) == Turn::none);
  t.device = t.want(0, true, false, 0, true, false);
  assert(t.device == Turn::mic);
  assert(t.want(10, true, false, Turn::prebuffer - 1, false, false) == Turn::mic);
  assert(t.want(10, true, false, 100, true, false) == Turn::speaker);      // a short answer, complete
  assert(t.want(20, true, true, rate, false, false) == Turn::mic);         // drives: stays
  assert(t.want(519, true, false, rate, false, false) == Turn::mic);
  t.device = t.want(520, true, false, rate, false, false);
  assert(t.device == Turn::speaker);
  assert(t.want(2519, true, false, 0, false, false) == Turn::speaker);     // host is late: wait, then listen
  assert(t.want(2520, true, false, 0, false, false) == Turn::mic);
  assert(t.want(3000, true, false, 0, true, true) == Turn::speaker);
  assert(t.want(3249, true, false, 0, true, false) == Turn::speaker);      // no echo of the last word
  assert(t.want(3250, true, false, 0, true, false) == Turn::mic);
  assert(t.want(3300, true, true, 0, true, false) == Turn::speaker);       // keeps it, touches no bus
  assert(t.want(3301, false, true, 0, true, false) == Turn::none);         // an update or standby ends it
  Turn w;
  w.device = Turn::mic;
  assert(w.want(0xffffff00u, true, true, rate, false, false) == Turn::mic);
  assert(w.want(100, true, false, rate, false, false) == Turn::mic);       // clock wrap
  assert(w.want(400, true, false, rate, false, false) == Turn::speaker);
}
