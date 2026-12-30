#pragma once
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/select.h>
#include <sys/socket.h>
#include <unistd.h>

// The voice connection: a WebSocket client on one non-blocking TCP socket, run by the task that calls
// it. Espressif's client brings a task of its own (7 KB of internal memory that the car does not have)
// and waits up to 10 s; here every wait asks stop() each 20 ms
// (only lwIP's close may take longer, when it has no memory for the goodbye). A lost first packet is sent again
// after 3 s, hence 5 s to connect. Both buffers come
// from the caller (PSRAM). Plain sockets, so tests/voice_wire.cpp runs this very file on a computer.
// The peer proves itself with the voice key inside the messages, not here. Its Sec-WebSocket-Accept is
// therefore not checked. Anything out of the ordinary ends the connection; the caller dials again.
namespace voice {
template<class Host>       // now(): ms, rest(ms), random(): 32 bits, stop(): give up at once
struct Wire {
  static constexpr size_t largest = 32 + 16 + 2048;            // Header and maxBody, see VoiceCore.h
  static constexpr size_t head = 8, txRoom = head + largest, rxRoom = 4352;
  static constexpr uint32_t connectMs = 5000, sendMs = 1500, askMs = 5000, deadMs = 15000;
  static_assert(rxRoom >= largest + 4, "a whole message must fit");
  Host& host;
  uint8_t *rx = nullptr, *tx = nullptr;
  int fd = -1;
  size_t have = 0;
  uint32_t heardAt = 0, askedAt = 0;

  explicit Wire(Host& h) : host(h) {}
  uint8_t* body() { return tx + head; }                         // the message to send is built here

  bool open(uint32_t address, uint16_t port, const char* path) {
    close();
    have = 0;
    const uint32_t began = host.now();
    fd = ::socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) return false;
    const int one = 1, flags = fcntl(fd, F_GETFL, 0);
    if (flags < 0 || fcntl(fd, F_SETFL, flags | O_NONBLOCK) < 0) return fail();
    setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
    sockaddr_in to = {};
    to.sin_family = AF_INET;
    to.sin_port = htons(port);
    to.sin_addr.s_addr = address;                               // network order
    if (::connect(fd, reinterpret_cast<sockaddr*>(&to), sizeof to) < 0) {
      if (errno != EINPROGRESS || !wait(true, began, connectMs)) return fail();
      int error = 0;
      socklen_t size = sizeof error;
      if (getsockopt(fd, SOL_SOCKET, SO_ERROR, &error, &size) < 0 || error) return fail();
    }
    char key[25];
    nonce(key);
    const uint32_t ip = ntohl(address);
    const int n = snprintf(reinterpret_cast<char*>(tx), txRoom,
                           "GET %s HTTP/1.1\r\nHost: %u.%u.%u.%u:%u\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                           "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n", path,
                           unsigned(ip >> 24), unsigned(ip >> 16 & 255), unsigned(ip >> 8 & 255), unsigned(ip & 255),
                           unsigned(port), key);
    if (n <= 0 || size_t(n) >= txRoom || !write(tx, size_t(n))) return fail();
    for (;;) {
      if (!wait(false, began, connectMs)) return fail();
      const int got = read();
      if (got < 0) return fail();
      for (size_t i = 3; i < have; ++i)
        if (!memcmp(rx + i - 3, "\r\n\r\n", 4)) {
          if (i < 12 || memcmp(rx, "HTTP/1.1 101", 12)) return fail();
          have -= i + 1;
          memmove(rx, rx + i + 1, have);
          heardAt = askedAt = host.now();
          return true;
        }
      if (have > 1024) return fail();
    }
  }

  // Sends the first n bytes of body(), masked in place.
  bool send(size_t n, uint8_t op = 2) {
    if (fd < 0 || n > largest) return false;
    uint8_t* p = body();
    const uint32_t mask = host.random();
    uint8_t m[4];
    memcpy(m, &mask, 4);
    for (size_t i = 0; i < n; ++i) p[i] ^= m[i & 3];
    memcpy(p -= 4, m, 4);
    if (n < 126) *--p = uint8_t(0x80 | n);
    else { *--p = uint8_t(n); *--p = uint8_t(n >> 8); *--p = 0x80 | 126; }
    *--p = uint8_t(0x80 | op);
    return write(p, size_t(body() + n - p));
  }

  // Takes what has arrived, without waiting. False: the connection is over.
  template<class Take> bool receive(Take take) {
    if (fd < 0) return false;
    const int got = read();
    if (got < 0) return false;
    const uint32_t now = host.now();
    if (got) heardAt = now;
    size_t at = 0;
    while (have - at >= 2) {
      const uint8_t *p = rx + at, op = p[0] & 15;
      size_t n = p[1] & 127, skip = 2;
      if ((p[0] & 0xf0) != 0x80 || p[1] & 0x80 || n == 127) return false;     // in pieces, masked or far too long
      if (n == 126) {
        if (have - at < 4) break;
        n = size_t(p[2]) << 8 | p[3];
        skip = 4;
      }
      if (n > largest || (op > 7 && n > 125)) return false;
      if (have - at < skip + n) break;
      if (op == 2) take(p + skip, n);
      else if (op == 9) { memcpy(body(), p + skip, n); if (!send(n, 10)) return false; }
      else if (op != 10) return false;                          // 8 closes; text and the rest are not spoken here
      at += skip + n;
    }
    have -= at;
    if (at && have) memmove(rx, rx + at, have);
    // The host pings only a rover it does not hear. Ask it, or a dead one would stay "online".
    if (now - heardAt >= deadMs) return false;
    if (now - heardAt >= askMs && now - askedAt >= askMs) { askedAt = now; return send(0, 9); }
    return true;
  }

  void close() {
    if (fd >= 0) ::close(fd);
    fd = -1;
  }

 private:
  bool fail() { close(); return false; }
  bool wait(bool toWrite, uint32_t began, uint32_t most) {
    while (!host.stop() && host.now() - began < most) {
      fd_set set;
      FD_ZERO(&set);
      FD_SET(fd, &set);
      timeval t = {0, 20000};
      const int n = ::select(fd + 1, toWrite ? nullptr : &set, toWrite ? &set : nullptr, nullptr, &t);
      if (n > 0) return true;
      if (n < 0 && errno != EINTR) return false;
    }
    return false;
  }
  int read() {                                                  // bytes, 0: none yet, -1: over
    if (have >= rxRoom) return -1;
    const int n = ::recv(fd, rx + have, rxRoom - have, 0);
    if (n > 0) { have += size_t(n); return n; }
    return n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR) ? 0 : -1;
  }
  bool write(const uint8_t* p, size_t n) {
    const uint32_t began = host.now();
    while (n) {
      const int did = ::send(fd, p, n, 0);
      if (did > 0) { p += did; n -= size_t(did); continue; }
      if (did == 0 || (errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR && errno != ENOMEM)) return false;
      if (errno == ENOMEM) host.rest(5);                        // lwIP: no buffer at this moment
      if (!wait(true, began, sendMs)) return false;
    }
    return true;
  }
  void nonce(char* out) {
    static const char set[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    for (int i = 0; i < 21; ++i) out[i] = set[host.random() & 63];
    out[21] = set[host.random() & 0x30];                        // 16 bytes: the last character holds two bits
    memcpy(out + 22, "==", 3);
  }
};
}
