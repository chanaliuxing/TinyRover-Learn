// The car's voice connection (VoiceWire.h) on this computer, loopback only. Without arguments: a pretend
// host that behaves badly. With a port: a bridge for test_voice.py, messages with a 2-byte length on
// standard input and output, so the real gateway talks to the very code the car runs.
#include <arpa/inet.h>
#include <assert.h>
#include <atomic>
#include <chrono>
#include <functional>
#include <signal.h>
#include <stdlib.h>
#include <string>
#include <thread>
#include <vector>
#include "../firmware/cores3/TinyRover/VoiceCore.h"
#include "../firmware/cores3/TinyRover/VoiceWire.h"
using namespace voice;

struct Pc {
  std::atomic<bool> halt{false};
  std::atomic<uint32_t> skip{0xfffff000u};         // the clock wraps during the test
  uint32_t now() {
    return skip + uint32_t(std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::steady_clock::now().time_since_epoch()).count());
  }
  void rest(uint32_t ms) { std::this_thread::sleep_for(std::chrono::milliseconds(ms)); }
  uint32_t random() { return uint32_t(::random()) * 2654435761u; }
  bool stop() { return halt; }
};
using Car = Wire<Pc>;
static_assert(Car::largest == 32 + sizeof(Header) + maxBody, "the largest message");
struct Box { uint8_t rx[Car::rxRoom], tx[Car::txRoom + 16]; };
static void give(Car& w, Box& b) {
  memset(b.tx, 0xa5, sizeof b.tx);
  w.rx = b.rx;
  w.tx = b.tx + 8;
}
static void whole(const Box& b) {                  // nothing written outside
  for (int i = 0; i < 8; ++i) assert(b.tx[i] == 0xa5 && b.tx[sizeof b.tx - 1 - i] == 0xa5);
}

struct Server {
  int door = -1, fd = -1;
  uint16_t port = 0;
  Server() {
    door = socket(AF_INET, SOCK_STREAM, 0);
    sockaddr_in a = {};
    a.sin_family = AF_INET;
    a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    socklen_t n = sizeof a;
    assert(!bind(door, reinterpret_cast<sockaddr*>(&a), n) && !listen(door, 4));
    assert(!getsockname(door, reinterpret_cast<sockaddr*>(&a), &n));
    port = ntohs(a.sin_port);
  }
  ~Server() { if (fd >= 0) close(fd); close(door); }
  std::string upTo(const std::string& end) {
    std::string s;
    char c;
    while (s.size() < end.size() || s.compare(s.size() - end.size(), end.size(), end)) {
      if (recv(fd, &c, 1, 0) != 1) return s;
      s += c;
    }
    return s;
  }
  std::string greet(const std::string& answer) {
    fd = accept(door, nullptr, nullptr);
    const auto s = upTo("\r\n\r\n");
    say(answer);
    return s;
  }
  void say(const std::string& s) { assert(::send(fd, s.data(), s.size(), 0) == int(s.size())); }
  std::string take(size_t n) {
    std::string s(n, 0);
    for (size_t i = 0; i < n;) { const int g = recv(fd, &s[i], n - i, 0); assert(g > 0); i += g; }
    return s;
  }
  std::pair<int, std::string> frame() {            // what a client sends: whole and masked
    auto h = take(2);
    assert(uint8_t(h[1]) & 0x80);
    size_t n = uint8_t(h[1]) & 127;
    if (n == 126) { auto l = take(2); n = uint8_t(l[0]) << 8 | uint8_t(l[1]); assert(n > 125); }
    auto m = take(4), s = take(n);
    for (size_t i = 0; i < n; ++i) s[i] ^= m[i & 3];
    return {uint8_t(h[0]), s};
  }
};
static const std::string yes = "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n\r\n";
static std::string binary(const std::string& s) {
  std::string f = "\x82";
  if (s.size() < 126) f += char(s.size());
  else { f += char(126); f += char(s.size() >> 8); f += char(s.size()); }
  return f + s;
}
static const uint32_t here = htonl(INADDR_LOOPBACK);

static void opened(const std::function<void(Server&, Car&, Pc&, Box&)>& test, const std::string& more = "") {
  Server server;
  Pc pc;
  Box box;
  Car car(pc);
  give(car, box);
  std::string asked;
  std::thread t([&]() { asked = server.greet(yes + more); });
  assert(car.open(here, server.port, "/voice"));
  t.join();
  assert(!asked.find("GET /voice HTTP/1.1\r\nHost: 127.0.0.1:"));
  const auto key = asked.find("Sec-WebSocket-Key: ");
  assert(key != std::string::npos && asked.substr(key + 41, 4) == "==\r\n");
  test(server, car, pc, box);
  car.close();
  car.close();
  whole(box);
}
static bool pump(Car& car, std::vector<std::string>& got, size_t want) {
  for (int i = 0; i < 400; ++i) {
    if (!car.receive([&](const uint8_t* p, size_t n) { got.emplace_back(reinterpret_cast<const char*>(p), n); })) return false;
    if (got.size() >= want && want) return true;
    std::this_thread::sleep_for(std::chrono::milliseconds(2));
  }
  return true;
}

static void selfTest() {
  const std::string big(Car::largest, 'b');
  opened([&](Server& s, Car& car, Pc&, Box& box) {  // both ways, every kind of length, and what came with the greeting
    std::vector<std::string> got;
    assert(pump(car, got, 1) && got.back() == "early");
    for (size_t n : {size_t(0), size_t(1), size_t(125), size_t(126), size_t(1328), Car::largest}) {
      for (size_t i = 0; i < n; ++i) car.body()[i] = uint8_t(i * 7);
      assert(car.send(n));
      whole(box);
      auto f = s.frame();
      assert(f.first == 0x82 && f.second.size() == n);
      for (size_t i = 0; i < n; ++i) assert(uint8_t(f.second[i]) == uint8_t(i * 7));
      s.say(binary(std::string(n, char('a' + n % 20))));
      assert(pump(car, got, got.size() + 1) && got.back() == std::string(n, char('a' + n % 20)));
    }
    assert(!car.send(Car::largest + 1));
    got.clear();                                    // one byte at a time, a ping in between
    for (char c : binary("slow") + "\x89\x02hi" + binary(big)) {
      s.say(std::string(1, c));
      assert(car.receive([&](const uint8_t* p, size_t n) { got.emplace_back(reinterpret_cast<const char*>(p), n); }));
    }
    assert(pump(car, got, 2) && got[0] == "slow" && got[1] == big);
    assert(s.frame() == std::make_pair(0x8a, std::string("hi")));
  }, binary("early"));
  opened([&](Server& s, Car& car, Pc&, Box&) {      // cut anywhere, many at once
    std::string all;
    for (int i = 0; i < 40; ++i) all += binary(std::string(size_t(i) * 53, char('A' + i % 26))) + (i % 7 ? "" : std::string("\x89\x02hi"));
    std::vector<std::string> got;
    std::thread t([&]() { for (size_t i = 0, k = 1; i < all.size(); i += k, k = k * 5 % 1999 + 1) s.say(all.substr(i, k)); });
    assert(pump(car, got, 40));
    t.join();
    assert(got.size() == 40);
    for (int i = 0; i < 40; ++i) assert(got[i] == std::string(size_t(i) * 53, char('A' + i % 26)));
    for (int i = 0; i < 6; ++i) assert(s.frame() == std::make_pair(0x8a, std::string("hi")));
  });
  const std::string bad[] = {"\x02\x01x", "\xc2\x01x", std::string("\x82\x81\0\0\0\0x", 7), "\x81\x01x", std::string("\x88\0", 2),
                             std::string("\x82\x7f\0\0\0\0\0\0\0\1x", 11), "\x82\x7e\xff\xff", std::string("\x82\x7e\x08\x31", 4),
                             std::string("\x89\x7e\0\x7e", 4), std::string("\x80\0", 2)};
  for (auto& b : bad) opened([&](Server& s, Car& car, Pc&, Box&) {
    std::vector<std::string> got;
    s.say(b);
    assert(!pump(car, got, 0) && got.empty());
  });
  opened([&](Server& s, Car& car, Pc&, Box&) {      // the host is gone
    std::vector<std::string> got;
    close(s.fd);
    s.fd = -1;
    assert(!pump(car, got, 0));
  });
  opened([&](Server& s, Car& car, Pc& pc, Box&) {   // it says nothing: it is asked, an answer keeps it, silence ends it
    std::vector<std::string> got;
    assert(pump(car, got, 0));
    pc.skip += 5000;
    assert(pump(car, got, 0) && s.frame() == std::make_pair(0x89, std::string()));
    s.say(std::string("\x8a\0", 2));
    assert(pump(car, got, 0));
    pc.skip += 10000;
    assert(pump(car, got, 0) && s.frame().first == 0x89);
    pc.skip += 5000;
    assert(!pump(car, got, 0));
  });
  for (bool halted : {false, true}) opened([&](Server&, Car& car, Pc& pc, Box&) {   // it no longer reads
    const uint32_t began = pc.now();
    std::thread t([&]() { if (halted) { pc.rest(100); pc.halt = true; } });
    while (car.send(Car::largest)) assert(pc.now() - began < 5000);
    t.join();
    const uint32_t took = pc.now() - began;
    assert(halted ? took < 600 : took >= Car::sendMs && took < Car::sendMs + 1000);
  });
  for (auto& answer : {std::string("HTTP/1.1 403 Forbidden\r\n\r\n"), std::string("HTTP/1.1 101"), std::string(3000, 'x'), std::string("\r\n\r\n")}) {
    Server s;
    Pc pc;
    Box box;
    Car car(pc);
    give(car, box);
    std::thread t([&]() { s.greet(answer); if (answer.size() == 12) { pc.rest(100); pc.halt = true; } });
    const uint32_t began = pc.now();
    assert(!car.open(here, s.port, "/voice") && car.fd == -1 && pc.now() - began < 1000);
    t.join();
    whole(box);
  }
  {                                                 // nobody listens; it answers nothing at all
    Pc pc;
    Box box;
    Car car(pc);
    give(car, box);
    uint16_t port;
    { Server s; port = s.port; }
    assert(!car.open(here, port, "/voice") && !car.send(1) && !car.receive([](const uint8_t*, size_t) {}));
    Server silent;
    const uint32_t began = pc.now();
    assert(!car.open(here, silent.port, "/voice"));
    const uint32_t took = pc.now() - began;
    assert(took >= Car::connectMs && took < Car::connectMs + 500);
  }
}

static int bridge(uint16_t port) {
  Pc pc;
  Box box;
  Car car(pc);
  give(car, box);
  if (!car.open(here, port, "/voice")) return 3;
  assert(::write(1, "\0\0", 2) == 2);              // it is up
  fcntl(0, F_SETFL, fcntl(0, F_GETFL, 0) | O_NONBLOCK);
  std::string in;
  for (;;) {
    char some[4096];
    const auto n = ::read(0, some, sizeof some);
    if (!n) return 0;
    if (n > 0) in.append(some, size_t(n));
    while (in.size() >= 2) {
      const size_t size = uint8_t(in[0]) << 8 | uint8_t(in[1]);
      if (in.size() < 2 + size) break;
      memcpy(car.body(), in.data() + 2, size);
      if (!car.send(size)) return 4;
      in.erase(0, 2 + size);
    }
    if (!car.receive([](const uint8_t* p, size_t size) {
          std::string out = {char(size >> 8), char(size)};
          out.append(reinterpret_cast<const char*>(p), size);
          for (size_t i = 0; i < out.size();) { const auto did = ::write(1, out.data() + i, out.size() - i); if (did > 0) i += size_t(did); }
        })) return 5;
    pc.rest(1);
  }
}

int main(int count, char** words) {
  signal(SIGPIPE, SIG_IGN);
  if (count == 2) return bridge(uint16_t(atoi(words[1])));
  selfTest();
}
