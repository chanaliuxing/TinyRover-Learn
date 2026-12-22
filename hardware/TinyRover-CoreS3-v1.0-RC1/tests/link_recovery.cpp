#include "../firmware/cores3/TinyRover/LinkRecovery.h"
#include <cassert>
#include <cstdio>
#include <cstring>

struct Bench {
  LinkRecovery recovery;
  SocketState socket;
  DisconnectJournal journal;
  DisconnectRecord flash;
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
    memcpy(blob, &journal.record, sizeof blob);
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
  assert(b.flash.first == wifiDisconnected && b.flash.firstDetail == 201);
  assert(b.flash.recoveredMs == 7150 && b.starts == 2 && b.stops == 1);

  b.wifiLost(8000, wifiLostIp);
  b.ip = true;  // LOST_IP and GOT_IP can both arrive before the sender polls.
  assert(b.tick(8001) == LinkRecovery::stopSocket);
  assert(b.tick(9000) == LinkRecovery::idle);
  assert(b.tick(9001) == LinkRecovery::startSocket);
  b.heartbeat(9200);
  assert(b.journal.record.first == wifiLostIp && b.journal.record.recoveredMs == 9200);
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
  assert(b.journal.record.first == hostCloseFrame && b.journal.record.firstDetail == 1001);
  assert(b.journal.record.last == websocketCloseTimeout);
  assert(b.tick(3499) == LinkRecovery::idle);
  assert(b.tick(3500) == LinkRecovery::startSocket);
  b.heartbeat(3600);
  b.persist(3600);
  assert(b.flash.recoveredMs == 3600 && b.starts == 2 && b.stops == 1);

  b.socket.closing = true;
  b.socket.closeAt = 3700;
  b.socket.failed = true;  // Normal CLOSED arrives instead of a timeout.
  b.journal.observe(websocketClosed, 0, b.starts, 3750);
  assert(b.tick(3750) == LinkRecovery::stopSocket);
  assert(b.journal.record.last == websocketClosed);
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
  assert(b.journal.record.first == websocketHeartbeatTimeout);
  assert(b.tick(start + 4798) == LinkRecovery::idle);
  assert(b.tick(start + 4799) == LinkRecovery::startSocket);
  b.heartbeat(start + 4800);
  assert(b.journal.record.recoveredMs == start + 4800 && !b.wifiRetries);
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
  assert(b.journal.record.first == websocketConnectTimeout);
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
  assert(b.journal.record.lastMs == 1001 && b.journal.record.last == websocketDisconnected);
  b.persist(1999);
  assert(b.writes == 0);
  b.persist(2000);
  assert(b.writes == 1 && !b.flash.recoveredMs);
  b.journal.recovered(4000);
  b.persist(16999);
  assert(b.writes == 1);
  b.persist(17000, false);
  assert(b.writes == 1 && !b.flash.recoveredMs);
  b.persist(31999);
  assert(b.writes == 1);
  b.persist(32000);
  assert(b.writes == 2 && b.flash.recoveredMs == 4000);
  b.persist(52000);
  assert(b.writes == 2);

  DisconnectJournal rebooted;
  rebooted.begin(3, 4, b.flash);
  assert(rebooted.record.bootHigh == 1 && rebooted.record.bootLow == 2);
  assert(rebooted.record.first == wifiDisconnected && rebooted.record.firstMs == 1000);
  assert(rebooted.record.last == websocketDisconnected && rebooted.record.lastMs == 1001);
  assert(rebooted.record.session == 3 && rebooted.record.recoveredMs == 4000);
  assert(!rebooted.pending(1000));
  rebooted.observe(websocketError, 0, 1, 1005);
  assert(rebooted.record.bootHigh == 3 && rebooted.record.bootLow == 4);
  assert(rebooted.record.recoveredMs == 0 && rebooted.record.first == websocketError);
  assert(rebooted.pending(2005));
  const uint32_t inFlight = rebooted.revision;
  rebooted.recovered(2100);
  rebooted.committed(inFlight);
  assert(rebooted.pending(17005));  // Write completion cannot lose a newer update.
  auto invalid = b.flash;
  invalid.version = 42;
  DisconnectJournal badVersion;
  badVersion.begin(0, 0, invalid);
  assert(!badVersion.record.valid());
  puts("PASS durable record serialization, reload, deduplication and write retry");
}

int main() {
  wifiDrop();
  closingTimeout();
  silentHeartbeat();
  startupRetries();
  restoreJournal();
}
