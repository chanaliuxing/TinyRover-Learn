#pragma once
#include <stdint.h>

enum LinkEvent : uint32_t {
  wifiDisconnected = 1, wifiGotIp, websocketConnected, websocketDisconnected,
  websocketError, websocketClosed, hostCloseFrame, appHeartbeatLate, websocketSendAborted,
  websocketSendIncomplete, wifiLostIp, websocketCloseTimeout, websocketHeartbeatTimeout,
  websocketConnectTimeout, websocketStartFailed, wifiUnavailable
};

struct SocketState {
  uint32_t heartbeatAt = 0, closeAt = 0;
  bool heartbeat = false, closing = false, failed = false, wifiLost = false;
};

// The sender alone applies these decisions. Callbacks only update SocketState.
// All intervals use unsigned subtraction so retries also work across millis wrap.
class LinkRecovery {
 public:
  enum Action { idle, waitForClose, reconnectWifi, startSocket, stopSocket, renewWifi };
  struct Decision {
    Action action;
    LinkEvent reason;
    Decision(Action action, LinkEvent reason = {}) : action(action), reason(reason) {}
  };

  Decision step(uint32_t now, bool hasIp, const SocketState& socket) {
    if (running && socket.heartbeat) {
      retryDelay = 0;
      heardAt = now;
      renewAfter = 30000;
    }
    if (!hasIp) {
      if (running) return stop(now, socket.wifiLost ? LinkEvent{} : wifiUnavailable);
      if (!wifiWaiting || now - wifiAt >= wifiDelay) {
        wifiWaiting = true;
        wifiAt = now;
        wifiDelay = nextDelay(wifiDelay, 2000);
        return {reconnectWifi};
      }
      return {idle};
    }
    wifiWaiting = false;
    wifiDelay = 0;
    if (running) {
      if (socket.wifiLost || socket.failed) return stop(now);
      if (socket.closing) {
        if (now - socket.closeAt >= 1500) return stop(now, websocketCloseTimeout);
        return {waitForClose};
      }
      if (socket.heartbeat && now - socket.heartbeatAt >= 3500)
        return stop(now, websocketHeartbeatTimeout);
      if (!socket.heartbeat && now - startedAt >= 15000)
        return stop(now, websocketConnectTimeout);
      return {idle};
    }
    // "Has an address" can be wrong: Arduino keeps it after a disconnect with reason 2, and a dead radio
    // keeps it too. So join Wi-Fi afresh, after 30 s and then every 5 min; harmless if the host is off.
    if (renewAfter && now - heardAt >= renewAfter) {
      heardAt = now;
      renewAfter = 300000;
      return {renewWifi};
    }
    if (socketWaiting && now - stoppedAt < retryDelay) return {idle};
    running = true;
    socketWaiting = false;
    startedAt = now;
    return {startSocket};
  }

 private:
  bool running = false, socketWaiting = false, wifiWaiting = false;
  uint32_t heardAt = 0, renewAfter = 0;             // 0: no host has answered since the start
  uint32_t startedAt = 0, stoppedAt = 0, retryDelay = 0, wifiAt = 0, wifiDelay = 0;

  static uint32_t nextDelay(uint32_t last, uint32_t first) {
    if (!last) return first;
    return last < 8000 ? last * 2 : 15000;
  }

  Decision stop(uint32_t now, LinkEvent reason = {}) {
    running = false;
    socketWaiting = true;
    stoppedAt = now;
    retryDelay = nextDelay(retryDelay, 1000);
    return {stopSocket, reason};
  }
};

inline bool disconnectReason(LinkEvent cause) {
  return cause >= wifiDisconnected && cause <= wifiUnavailable &&
         cause != wifiGotIp && cause != websocketConnected && cause != websocketSendIncomplete;
}

struct DisconnectRecord {
  uint64_t firstMs = 0, lastMs = 0, recoveredMs = 0;
  uint32_t version = 0, bootHigh = 0, bootLow = 0, session = 0;
  LinkEvent first = {}, last = {};
  uint32_t firstDetail = 0, lastDetail = 0;

  bool valid() const {
    return version == 1 && disconnectReason(first) && disconnectReason(last) &&
           firstMs <= lastMs && (!recoveredMs || recoveredMs >= lastMs);
  }
};
static_assert(sizeof(DisconnectRecord) == 56, "NVS record layout changed");

// Oldest first. One NVS blob keeps append and eviction in the same commit.
struct DisconnectHistory {
  static constexpr unsigned capacity = 4;
  uint32_t version = 1, count = 0;
  DisconnectRecord records[capacity];

  bool valid() const {
    if (version != 1 || !count || count > capacity) return false;
    for (unsigned i = 0; i < count; ++i)
      if (!records[i].valid()) return false;
    return true;
  }

  DisconnectRecord& append() {
    if (count == capacity) {
      for (unsigned i = 1; i < capacity; ++i) records[i - 1] = records[i];
      --count;
    }
    auto& record = records[count++];
    record = {};
    return record;
  }
};
static_assert(sizeof(DisconnectHistory) == 232, "NVS history layout changed");

// The sender alone repairs the network. If it hangs inside the network code, only a restart is left.
// A round takes at most some 30 s, also without Wi-Fi or a host. Never while driving.
inline bool senderStuck(uint32_t now, uint32_t lastRound, bool driving) {
  return lastRound && !driving && int32_t(now - lastRound) >= 45000;
}

// One record per outage. Identical notifications leave it unchanged.
// The caller serializes access and performs writes outside the lock.
class DisconnectJournal {
 public:
  DisconnectHistory history;
  uint32_t revision = 0;

  void begin(uint32_t high, uint32_t low, const DisconnectHistory& previous,
             const DisconnectRecord& legacy = {}) {
    bootHigh = high;
    bootLow = low;
    if (previous.valid()) history = previous;
    else if (legacy.valid()) history.append() = legacy;
  }

  void observe(LinkEvent cause, uint32_t detail, uint32_t session, uint64_t now) {
    if (!disconnectReason(cause)) return;
    // Late-heartbeat duration is useful in the RAM log; it isn't a new failure code.
    if (cause == appHeartbeatLate) detail = 0;
    if (!open) {
      auto& record = history.append();
      record.version = 1;
      record.bootHigh = bootHigh;
      record.bootLow = bootLow;
      record.session = session;
      record.first = record.last = cause;
      record.firstDetail = record.lastDetail = detail;
      record.firstMs = record.lastMs = now;
      open = true;
      seenReasons = 0;
    } else {
      auto& record = history.records[history.count - 1];
      const uint32_t bit = uint32_t(1) << cause;
      if ((seenReasons & bit) && seenDetail[cause] == detail) return;
      record.last = cause;
      record.lastDetail = detail;
      record.lastMs = now;
    }
    seenReasons |= uint32_t(1) << cause;
    seenDetail[cause] = detail;
    changed(now);
  }

  void recovered(uint64_t now) {
    if (!open) return;
    open = false;
    history.records[history.count - 1].recoveredMs = now;
    changed(now);
  }

  bool pending(uint64_t now) {
    if (revision == persistedRevision || now - dirtyAt < 1000 ||
        (attempted && now - attemptAt < 15000)) return false;
    attempted = true;
    attemptAt = now;
    return true;
  }

  void committed(uint32_t savedRevision) { persistedRevision = savedRevision; }

 private:
  uint32_t bootHigh = 0, bootLow = 0, persistedRevision = 0, seenReasons = 0;
  uint32_t seenDetail[wifiUnavailable + 1] = {};
  uint64_t dirtyAt = 0, attemptAt = 0;
  bool open = false, attempted = false;

  void changed(uint64_t now) {
    if (revision == persistedRevision) dirtyAt = now;
    ++revision;
  }
};
