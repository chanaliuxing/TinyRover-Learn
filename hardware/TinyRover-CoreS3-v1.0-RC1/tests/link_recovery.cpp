#include "../firmware/cores3/TinyRover/LinkRecovery.h"
#include <cassert>
#include <cstdio>
#include <cstring>

const DisconnectRecord& latest(const DisconnectHistory& history) {
  assert(history.valid());
  return history.records[history.count - 1];
}

struct Bench {
  LinkRecovery recovery;
  SocketState socket;
  DisconnectJournal journal;
  DisconnectHistory flash;
  bool ip = true, running = false;
  unsigned wifiRetries = 0, starts = 0, stops = 0, writes = 0;

  Bench() { journal.begin(1, 2, flash); }

  LinkRecovery::Action tick(uint64_t now) {
    const auto decision = recovery.step(uint32_t(now), ip, socket);
    if (decision.reason) journal.observe(decision.reason, 0, starts, now);
    switch (decision.action) {
      case LinkRecovery::reconnectWifi:
        assert(!ip && !running);
        ++wifiRetries;
        break;
      case LinkRecovery::startSocket:
        assert(ip && !running);
        socket = {};
        running = true;
        ++starts;
        break;
      case LinkRecovery::stopSocket:
        assert(running);
        running = false;
        ++stops;
        break;
      default:
        break;
    }
    return decision.action;
  }

  void heartbeat(uint64_t now) {
    assert(running && !socket.closing && !socket.wifiLost && !socket.failed);
    socket.heartbeat = true;
    socket.heartbeatAt = uint32_t(now);
    journal.recovered(now);
  }

  void wifiLost(uint64_t now, LinkEvent cause) {
    ip = false;
    socket.wifiLost = true;
    journal.observe(cause, cause == wifiDisconnected ? 201 : 0, starts, now);
  }

  void persist(uint64_t now, bool ok = true) {
    if (!journal.pending(now) || !ok) return;
    unsigned char blob[sizeof flash];
    memcpy(blob, &journal.history, sizeof blob);
    memcpy(&flash, blob, sizeof flash);
    ++writes;
    journal.committed(journal.revision);
  }
};

void wifiDrop() {
  Bench b;
  assert(b.tick(100) == LinkRecovery::startSocket);
  b.heartbeat(120);
  b.wifiLost(1000, wifiDisconnected);
  assert(b.tick(1000) == LinkRecovery::stopSocket);
  assert(b.tick(1001) == LinkRecovery::reconnectWifi);
  assert(b.tick(3000) == LinkRecovery::idle);
  assert(b.tick(3001) == LinkRecovery::reconnectWifi);
  assert(b.tick(7000) == LinkRecovery::idle);
  assert(b.tick(7001) == LinkRecovery::reconnectWifi);
  assert(b.starts == 1 && b.wifiRetries == 3);
  b.ip = true;
  assert(b.tick(7100) == LinkRecovery::startSocket);
  b.heartbeat(7150);
  b.persist(7150);
  assert(latest(b.flash).first == wifiDisconnected && latest(b.flash).firstDetail == 201);
  assert(latest(b.flash).recoveredMs == 7150 && b.starts == 2 && b.stops == 1);

  b.wifiLost(8000, wifiLostIp);
  b.ip = true;  // LOST_IP and GOT_IP can both arrive before the sender polls.
  assert(b.tick(8001) == LinkRecovery::stopSocket);
  assert(b.tick(9000) == LinkRecovery::idle);
  assert(b.tick(9001) == LinkRecovery::startSocket);
  b.heartbeat(9200);
  assert(latest(b.journal.history).first == wifiLostIp && latest(b.journal.history).recoveredMs == 9200);
  puts("PASS Wi-Fi drop, lost-IP and fast reacquisition");
}

void closingTimeout() {
  Bench b;
  assert(b.tick(100) == LinkRecovery::startSocket);
  b.heartbeat(800);
  b.socket.closing = true;
  b.socket.closeAt = 1000;
  b.journal.observe(hostCloseFrame, 1001, b.starts, 1000);
  assert(b.tick(1000) == LinkRecovery::waitForClose);
  assert(b.tick(2499) == LinkRecovery::waitForClose);
  assert(b.tick(2500) == LinkRecovery::stopSocket);  // No CLOSED or TCP FIN.
  assert(latest(b.journal.history).first == hostCloseFrame && latest(b.journal.history).firstDetail == 1001);
  assert(latest(b.journal.history).last == websocketCloseTimeout);
  assert(b.tick(3499) == LinkRecovery::idle);
  assert(b.tick(3500) == LinkRecovery::startSocket);
  b.heartbeat(3600);
  b.persist(3600);
  assert(latest(b.flash).recoveredMs == 3600 && b.starts == 2 && b.stops == 1);

  b.socket.closing = true;
  b.socket.closeAt = 3700;
  b.socket.failed = true;  // Normal CLOSED arrives instead of a timeout.
  b.journal.observe(websocketClosed, 0, b.starts, 3750);
  assert(b.tick(3750) == LinkRecovery::stopSocket);
  assert(latest(b.journal.history).last == websocketClosed);
  assert(b.wifiRetries == 0);
  puts("PASS WebSocket close with and without CLOSED callback");
}

void silentHeartbeat() {
  Bench b;
  const uint64_t start = UINT32_MAX - 100;
  assert(b.tick(start) == LinkRecovery::startSocket);
  b.heartbeat(start + 10);
  b.heartbeat(start + 299);
  assert(b.tick(start + 3798) == LinkRecovery::idle);
  assert(b.tick(start + 3799) == LinkRecovery::stopSocket);
  assert(latest(b.journal.history).first == websocketHeartbeatTimeout);
  assert(b.tick(start + 4798) == LinkRecovery::idle);
  assert(b.tick(start + 4799) == LinkRecovery::startSocket);
  b.heartbeat(start + 4800);
  assert(latest(b.journal.history).recoveredMs == start + 4800 && !b.wifiRetries);
  puts("PASS silent heartbeat timeout and millis wrap");
}

void startupRetries() {
  Bench b;
  assert(b.tick(100) == LinkRecovery::startSocket);
  b.socket.failed = true;  // SDK start or connection error.
  assert(b.tick(101) == LinkRecovery::stopSocket);
  assert(b.tick(1100) == LinkRecovery::idle);
  assert(b.tick(1101) == LinkRecovery::startSocket);
  assert(b.tick(16100) == LinkRecovery::idle);
  assert(b.tick(16101) == LinkRecovery::stopSocket);
  assert(latest(b.journal.history).first == websocketConnectTimeout);
  assert(b.tick(18100) == LinkRecovery::idle);
  assert(b.tick(18101) == LinkRecovery::startSocket);
  b.heartbeat(18111);
  assert(b.tick(18111) == LinkRecovery::idle);
  b.socket.failed = true;
  assert(b.tick(18112) == LinkRecovery::stopSocket);
  assert(b.tick(19112) == LinkRecovery::startSocket);  // Backoff reset by HB.
  puts("PASS failed starts, missing first HB and reset of retry backoff");
}

void restoreJournal() {
  Bench b;
  b.journal.observe(wifiDisconnected, 201, 3, 1000);
  b.journal.observe(websocketDisconnected, 0, 3, 1001);
  b.journal.observe(wifiDisconnected, 201, 3, 1002);
  assert(latest(b.journal.history).lastMs == 1001 && latest(b.journal.history).last == websocketDisconnected);
  b.persist(1999);
  assert(b.writes == 0);
  b.persist(2000);
  assert(b.writes == 1 && !latest(b.flash).recoveredMs);
  b.journal.recovered(4000);
  b.persist(16999);
  assert(b.writes == 1);
  b.persist(17000, false);
  assert(b.writes == 1 && !latest(b.flash).recoveredMs);
  b.persist(31999);
  assert(b.writes == 1);
  b.persist(32000);
  assert(b.writes == 2 && latest(b.flash).recoveredMs == 4000);
  b.persist(52000);
  assert(b.writes == 2);

  DisconnectJournal rebooted;
  rebooted.begin(3, 4, b.flash);
  assert(latest(rebooted.history).bootHigh == 1 && latest(rebooted.history).bootLow == 2);
  assert(latest(rebooted.history).first == wifiDisconnected && latest(rebooted.history).firstMs == 1000);
  assert(latest(rebooted.history).last == websocketDisconnected && latest(rebooted.history).lastMs == 1001);
  assert(latest(rebooted.history).session == 3 && latest(rebooted.history).recoveredMs == 4000);
  assert(!rebooted.pending(1000));
  rebooted.observe(websocketError, 0, 1, 1005);
  assert(latest(rebooted.history).bootHigh == 3 && latest(rebooted.history).bootLow == 4);
  assert(latest(rebooted.history).recoveredMs == 0 && latest(rebooted.history).first == websocketError);
  assert(rebooted.pending(2005));
  const uint32_t inFlight = rebooted.revision;
  rebooted.recovered(2100);
  rebooted.committed(inFlight);
  assert(rebooted.pending(17005));  // Write completion cannot lose a newer update.
  assert(rebooted.history.count == 2);
  assert(rebooted.history.records[0].firstMs == 1000);
  auto invalid = b.flash;
  invalid.version = 42;
  DisconnectJournal badVersion;
  badVersion.begin(0, 0, invalid);
  assert(!badVersion.history.valid());
  puts("PASS durable record serialization, reload, deduplication and write retry");
}

void historyAcrossPowerCycles() {
  Bench b;
  b.journal.observe(appHeartbeatLate, 360, 5, 1000);
  b.journal.observe(websocketClosed, 0, 5, 1500);
  b.journal.recovered(2000);
  b.persist(2000);
  const auto first = latest(b.flash);

  // Restore a committed blob into a fresh instance with all RAM state gone.
  DisconnectJournal afterPowerLoss;
  afterPowerLoss.begin(3, 4, b.flash);
  afterPowerLoss.observe(websocketSendAborted, 0, 7, 11556);
  assert(afterPowerLoss.pending(12556));
  assert(afterPowerLoss.history.count == 2);
  assert(memcmp(&afterPowerLoss.history.records[0], &first, sizeof first) == 0);
  assert(latest(afterPowerLoss.history).bootHigh == 3);
  assert(latest(afterPowerLoss.history).first == websocketSendAborted);
  const auto newRecord = latest(afterPowerLoss.history);
  unsigned char flash[sizeof b.flash];
  memcpy(flash, &afterPowerLoss.history, sizeof flash);

  DisconnectHistory readback;
  memcpy(&readback, flash, sizeof readback);
  DisconnectJournal readAfterSecondPowerLoss;
  readAfterSecondPowerLoss.begin(5, 6, readback);
  assert(readAfterSecondPowerLoss.history.count == 2);
  assert(memcmp(&readAfterSecondPowerLoss.history.records[0], &first, sizeof first) == 0);
  assert(memcmp(&readAfterSecondPowerLoss.history.records[1], &newRecord, sizeof newRecord) == 0);
  assert(!readAfterSecondPowerLoss.pending(2000));
  puts("PASS both disconnects survive simulated power cycles across different boot IDs");
}

void migrationAndEviction() {
  Bench b;
  b.journal.observe(wifiLostIp, 0, 11, 100);
  b.persist(1100);
  const auto legacy = latest(b.flash);
  DisconnectHistory invalid;
  invalid.count = DisconnectHistory::capacity + 1;
  DisconnectJournal migrated;
  migrated.begin(7, 8, invalid, legacy);
  assert(migrated.history.count == 1);
  assert(memcmp(&latest(migrated.history), &legacy, sizeof legacy) == 0);
  assert(!migrated.pending(2000));

  for (unsigned i = 1; i <= DisconnectHistory::capacity; ++i) {
    migrated.observe(websocketError, 0, i + 11, i * 100);
    migrated.recovered(i * 100 + 50);
  }
  assert(migrated.history.valid() && migrated.history.count == DisconnectHistory::capacity);
  for (unsigned i = 0; i < DisconnectHistory::capacity; ++i)
    assert(migrated.history.records[i].session == i + 12);
  assert(migrated.pending(2000));
  DisconnectJournal preferHistory;
  preferHistory.begin(9, 10, migrated.history, legacy);
  assert(memcmp(&preferHistory.history, &migrated.history, sizeof migrated.history) == 0);
  puts("PASS legacy import, bounded history eviction and priority of new storage");
}

// Wi-Fi claims an address but nothing passes: every new socket fails.
void deadWifi() {
  Bench b;
  assert(b.tick(100) == LinkRecovery::startSocket);
  b.heartbeat(1000);
  b.tick(1000);
  unsigned renewed = 0;
  uint64_t first = 0, second = 0;
  for (uint64_t t = 1010; t < 400000; t += 10) {
    if (b.tick(t) == LinkRecovery::renewWifi) { ++renewed; (renewed == 1 ? first : second) = t; }
    if (b.running) b.socket.failed = true;
  }
  assert(renewed == 2 && first >= 31000 && first < 35000 && second >= first + 300000);
  Bench fresh;                                      // no host ever answered: leave Wi-Fi alone
  for (uint64_t t = 100; t < 400000; t += 10) {
    assert(fresh.tick(t) != LinkRecovery::renewWifi);
    if (fresh.running) fresh.socket.failed = true;
  }
}

void stuckSender() {
  assert(!senderStuck(60000, 0, false));            // not started yet, or setup mode
  assert(!senderStuck(45999, 1000, false) && senderStuck(46000, 1000, false));
  assert(!senderStuck(90000, 1000, true));          // never while driving
  assert(!senderStuck(1000, 1001, false));          // a round between the two readings
  assert(senderStuck(45000, 0xffffff00u, false) && !senderStuck(44000, 0xffffff00u, false));   // clock wrap
}

int main() {
  stuckSender();
  deadWifi();
  wifiDrop();
  closingTimeout();
  silentHeartbeat();
  startupRetries();
  restoreJournal();
  historyAcrossPowerCycles();
  migrationAndEviction();
}
