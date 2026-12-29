#include "../firmware/cores3/TinyRover/VoiceCore.h"
#include "../firmware/cores3/TinyRover/PanelPower.h"
#include <cassert>
#include <optional>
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

static void videoRecoveryTest() {
  VideoRecovery recovery;
  SocketAdmission slot;
  std::atomic<bool> started{true}, shed{false};
  uint32_t free = 35999, largest = 13300;
  const auto poll = [&](uint32_t t, uint32_t tag, uint32_t queued, uint64_t age, bool paused) {
    return recovery.poll(slot, 0xfffffff0u + t, tag, queued, age, paused,
                         [&]() { return free; }, [&]() { return largest; }, started, shed);
  };
  assert(slot.tryVoice());
  assert(poll(0, 7, 7, 0, false) == 1 && slot.videoWanted());
  slot.endVoice();
  // The queue is never empty. Each replacement is a different fresh JPEG.
  for (unsigned t = 0; t < 4000; t += 40) {
    assert(poll(t, 7, 7, t % 80000, false) == 40 && !slot.tryVoice());
    assert(recovery.fault.load() == VideoRecovery::clear);
  }
  assert(shed && poll(4000, 7, 7, 200, false) == 40);
  assert(recovery.fault.load() == VideoRecovery::total);
  largest = 11999;
  assert(poll(4040, 7, 7, 0, false) == 40 && recovery.fault.load() == VideoRecovery::both);
  free = 36000;
  assert(poll(4080, 7, 7, 0, false) == 40 && recovery.fault.load() == VideoRecovery::block);
  // Even recovered RAM cannot authorize a stale picture or an old session.
  largest = 12000;
  assert(poll(4120, 7, 7, 300000, false) == 40 && !slot.videoWanted());
  assert(poll(4160, 8, 7, 0, false) == 40 && !slot.videoWanted());
  // One final step image must survive the immediate return to pause.
  assert(poll(4200, 8, 8, 299999, true) == 0 && started);
  slot.endVideo();
  free = 30000;
  // At 1 Hz the stale gap releases priority, not the low-RAM history.
  for (unsigned t = 5000; t <= 9000; t += 1000) {
    assert(poll(t, 8, 8, 0, false) == 40);
    assert(poll(t + 400, 8, 8, 400000, false) == 40 && !slot.videoWanted());
    assert(poll(t + 800, 8, 0, 0, false) == 40);
  }
  assert(recovery.fault.load() == VideoRecovery::total);
  assert(poll(9900, 8, 8, 900000, true) == 40 && !slot.videoWanted());
  assert(recovery.fault.load() == VideoRecovery::clear);
  assert(poll(10000, 8, 8, 0, false) == 40 && slot.videoWanted());
  assert(poll(10040, 0, 8, 40000, false) == 40 && !slot.videoWanted());
  assert(!recovery.session);
  assert(poll(10100, 9, 9, 0, false) == 40);
  assert(poll(11600, 9, 9, 1500000, false) == 40 && !recovery.session);
  assert(poll(11700, 9, 9, 0, false) == 40);
  assert(poll(11800, 10, 10, 0, false) == 40 && recovery.session == 10);
  assert(poll(15700, 10, 10, 0, false) == 40 && recovery.fault.load() == VideoRecovery::clear);
}

static void callbackRetirementTest() {
  VoiceEvents events;
  SocketClose watch;
  uint32_t now = 0xffffff00u;
  auto clock = [&]() { return now; };
  std::atomic<bool> lost{false};
  Inbox inbox;
  Speech speech;
  int16_t samples[8] = {};
  speech.data = samples;
  speech.size = 8;
  const uint8_t pcm[] = {11, 0};
  void* old = events.begin();
  void* current = nullptr;
  // Suspend at the exact gap between initial generation check and claim.
  // The old callback resumes after the new call has received data.
  VoiceEvents::Lease late(events, old, [&]() {
    events.retire(lost, watch, clock, []() { assert(false); });
    current = events.begin();
    lost.store(false);
    VoiceEvents::Lease fresh(events, current);
    assert(fresh);
    inbox.have = 17;
    assert(speech.push(pcm, 1));
  });
  if (late) { inbox.have = 0; lost.store(true); speech.cancel(); }
  assert(!late && !lost && inbox.have == 17 && speech.ready() == 1);
  assert(!events.users.load() && events.accepts(current));

  // Pause after the second check. The owner must yield until the lease
  // exits, even if the diagnostic timer fires. No SDK teardown yet.
  std::optional<VoiceEvents::Lease> writing;
  writing.emplace(events, current);
  assert(*writing);
  int waits = 0;
  events.retire(lost, watch, clock, [&]() {
    assert(lost && !events.accepts(current) && events.users.load() == 1);
    VoiceEvents::Lease refused(events, current);
    assert(!refused);
    assert(++waits <= 2);
    now += 2500;
    if (waits == 1) {
      assert(watch.overdue(clock) == SocketClose::idle);
      return;
    }
    assert(watch.overdue(clock) == SocketClose::draining);
    inbox.have = 23;
    assert(speech.push(pcm, 1));
    writing.reset();
  });
  assert(waits == 2 && inbox.have == 23 && speech.ready() == 2);
  assert(watch.overdue(clock) == SocketClose::idle && !events.users.load());
  speech.cancel();
  assert(speech.tail.load() == 0); // the reader advances its own position
  assert(!speech.ready());

  // Escape a non-returning fake yield in the test only. The owner cannot
  // reach cleanup while a callback is permanently suspended.
  current = events.begin();
  lost.store(false);
  writing.emplace(events, current);
  assert(*writing);
  struct Stuck {};
  bool cleaned = false;
  try {
    events.retire(lost, watch, clock, []() { throw Stuck{}; });
    cleaned = true;
  } catch (const Stuck&) {}
  for (int j = 0; j < 100; ++j) {
    now += 60000;
    assert(lost && !cleaned && events.users.load() == 1 && !events.accepts(current));
    assert(watch.overdue(clock) == SocketClose::draining);
  }
}

static void closeTest() {
  SocketClose watch;
  VoiceEvents events;
  std::atomic<bool> lost{false};
  uint32_t now = 0xffffff00u;
  auto clock = [&]() { return now; };
  void* old = events.begin();
  assert(events.accepts(old));
  events.retire(lost, watch, clock, []() { assert(false); });
  int calls = 0;
  // Read from the independent observer while the fake SDK is inside each call.
  watch.run(true, clock, [&]() {
    assert(!events.accepts(old));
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
    assert(!events.accepts(old) && watch.overdue(clock) == SocketClose::destroying);
  });
  assert(calls == 3 && watch.overdue(clock) == SocketClose::idle);
  void* next = events.begin();
  assert(events.accepts(next) && !events.accepts(old));
  events.retire(lost, watch, clock, []() { assert(false); });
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
      assert(entered == 1 && !events.accepts(next));
    }
  }
}

int main() {
  videoRecoveryTest();
  callbackRetirementTest();
  closeTest();
  Screen none, grey, red;
  // One slot covers the voice worker stack, client and SDK start. A
  // video request after the final RAM check cannot spend the same bytes.
  SocketAdmission slot;
  assert(slot.tryVoice());
  assert(!slot.tryVoice());
  assert(canAllocate(36000, 13300, beforeSdkTask));
  assert(!slot.tryVideo() && slot.videoWanted());
  assert(!slot.tryVideo());   // retry while SDK start is still running
  slot.endVoice();
  assert(!slot.tryVoice());   // video retains priority across the handoff
  assert(slot.tryVideo());
  assert(!canAllocate(36000 - sdkStack, 13300, beforeSocket));
  assert(!slot.tryVoice());
  slot.endVideo();
  // Video first. Failure also gives the slot back before socket cleanup.
  assert(slot.tryVideo() && !slot.tryVoice());
  slot.endVideo();
  assert(slot.tryVoice());
  assert(!slot.tryVideo());
  slot.endVideo();            // session lost while yielding
  assert(!slot.videoWanted() && !slot.tryVoice());
  slot.endVoice();
  assert(slot.tryVoice());    // failed voice worker creation
  slot.endVoice();
  assert(slot.tryVideo());
  slot.endVideo();
  // A stuck voice teardown never grants a low-memory exception.
  // No new dialer may take the slot, even between successive polls.
  for (unsigned j = 0; j < 10000; ++j) {
    assert(slot.tryVideo() && !slot.tryVoice());
    assert(videoRetryMs(35999, 13300) == 40);
    assert(videoRetryMs(44000, 11999) == 40);
  }
  assert(slot.tryVideo() && videoRetryMs(36000, 12000) == 0);
  slot.endVideo();
  assert(slot.tryVoice());
  slot.endVoice();
  // Model admission is unchanged. The stack budget is spent once, not
  // charged again after each allocation. An already running mic gets priority.
  static_assert(roomToStart == 48000 && blockToStart == 12000 && roomToStay == 20000);
  assert(beforeNetwork == 43168 && beforeSocket == 36000 && beforeSdkTask == 31168);
  for (auto needed : {roomToStart, beforeMic, beforeNetwork, beforeSocket, beforeSdkTask}) {
    assert(canAllocate(needed, blockToStart, needed));
    assert(!canAllocate(needed - 1, blockToStart, needed));
    assert(!canAllocate(needed, blockToStart - 1, needed));
  }
  // V36 at rest: neither observed endpoint admits a dialer. Model the
  // return of just the image SDK stack. Still refuse a fragmented heap.
  for (unsigned free : {38188, 41352}) {
    assert(!canAllocate(free, 13300, beforeNetwork));
    assert(canAllocate(free + 6144, 13300, beforeNetwork));
    assert(canAllocate(free + 6144 - networkStack - taskOverhead, 13300, beforeSocket));
    assert(!canAllocate(free + 6144 - networkStack - taskOverhead, 11999, beforeSocket));
  }
  assert(!canAllocate(45000, 25588, roomToStart));
  assert(canAllocate(45000, 25588, beforeNetwork));
  assert(canAllocate(45000 - networkStack - taskOverhead, 18000, beforeSocket));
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
  assert(!recovery.ready(18000, true, true, 52992, 11999));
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

  // A message in pieces, a lost piece, and lengths that do not fit.
  uint8_t box[Inbox::room];
  char wire[100];
  for (int i = 0; i < 100; ++i) wire[i] = char(i);
  Inbox in;
  assert(!in.add(wire, 100, 0, 100));
  in.data = box;
  assert(in.add(wire, 100, 0, 100) == 100);
  assert(!in.add(wire, 30, 0, 100) && !in.add(wire + 30, 60, 30, 100) && in.add(wire + 90, 10, 90, 100) == 100);
  assert(!memcmp(box, wire, 100));
  assert(!in.add(wire, 30, 0, 100) && !in.add(wire + 60, 40, 60, 100) && !in.add(wire + 30, 71, 30, 100));
  assert(!in.add(wire, 40, 0, 40) && !in.add(wire, 100, 0, int(Inbox::room) + 1) && in.add(wire, 100, 0, 100) == 100);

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
