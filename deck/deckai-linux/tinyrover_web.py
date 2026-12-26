"""Deck-local HTTPS console. Only a local menu action opens a listener.
No generic proxy, cookie, saved password, autonomous hold loop or remote build switch.
"""
import hashlib
import ipaddress
import json
from pathlib import Path
import secrets
import ssl
import subprocess
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from tinyrover_web_ui import PAGE

PORT = 18787
LEASE = .15
ACTIONS = ("F", "B", "L", "R", "FL", "FR", "BL", "BR")


def certificate(address):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    # Never put key material in the installer, database or Home directory.
    with tempfile.TemporaryDirectory(dir=None if address == "127.0.0.1" else "/dev/shm") as tmp:
        key, crt = Path(tmp, "key"), Path(tmp, "crt")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=TinyRover", "-addext", "subjectAltName=IP:" + address,
                        "-keyout", key, "-out", crt], check=True, timeout=5,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        ctx.load_cert_chain(crt, key)
        return ctx, hashlib.sha256(ssl.PEM_cert_to_DER_cert(crt.read_text())).hexdigest().upper()


class Server(ThreadingHTTPServer):
    def process_request(self, sock, addr):
        if self.slots.acquire(False):
            super().process_request(sock, addr)
        else:
            self.shutdown_request(sock)

    def process_request_thread(self, sock, addr):
        try:
            sock.settimeout(2)
            with self.ctx.wrap_socket(sock, server_side=True) as stream:
                self.finish_request(stream, addr)
        except OSError:
            pass
        finally:
            sock.close()
            self.slots.release()

    def handle_error(self, *args):
        pass


class Request(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True

    def log_message(self, *args):
        pass

    def call(self):
        web = self.server.web
        if self.headers.get_all("Host") != [web.url[8:]] or self.headers.get("Transfer-Encoding"):
            raise ValueError
        data = None
        if self.command == "POST":
            size = int(self.headers.get("Content-Length", "0"))
            if (self.headers.get_all("Origin") != [web.url] or not 0 < size <= 1024
                    or len(self.headers.get_all("Content-Length")) != 1
                    or self.headers.get_content_type() != "application/json"):
                raise ValueError
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError
        elif self.headers.get("Content-Length"):
            raise ValueError
        elif self.path == "/":
            return 200, PAGE
        auth = self.headers.get("Authorization", "")
        return web.route(self.path, auth[7:] if auth.startswith("Bearer ") else "", data)

    def do_GET(self):
        try:
            status, obj = self.call()
        except (ValueError, RecursionError):
            status, obj = 400, {"error": "request"}
        html = isinstance(obj, str)
        body = (obj if html else json.dumps(obj, allow_nan=False)).encode()
        self.send_response(status)
        self.send_header("Content-Type", ("text/html" if html else "application/json") + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'none'; connect-src 'self'; img-src data:; "
                         "frame-ancestors 'none'; base-uri 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'")
        if status >= 400:
            self.close_connection = True
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    do_POST = do_GET


class WebConsole:
    def __init__(self, source, console, *, manual, busy):
        self.source, self.console, self.manual, self.busy = source, console, manual, busy
        self.code = f"{secrets.randbelow(100000000):08d}"
        self.lock = threading.Lock()
        self.reader = threading.Lock()
        self.closed = threading.Event()
        self.clients, self.failures = {}, []
        self.owner = self.binding = None
        self.expires = self.read_at = 0
        self.snapshot = None
        self.frame, self.frame_at = None, 0

    def start(self, address, port=PORT):
        ip = ipaddress.IPv4Address(address)
        if address != "127.0.0.1" and not any(ip in ipaddress.ip_network(n)
                                               for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
            raise ValueError("private Wi-Fi only")
        ctx, self.fingerprint = certificate(address)
        self.server = Server((address, port), Request)
        self.server.ctx, self.server.web, self.server.slots = ctx, self, threading.BoundedSemaphore(20)
        self.url = f"https://{address}:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, args=(.05,), daemon=True).start()
        threading.Thread(target=self.watch, daemon=True).start()
        return self

    def close(self):
        self.closed.set()
        with self.lock:
            self.end()
            self.clients.clear()
        self.server.shutdown()
        self.server.server_close()

    def watch(self):
        while not self.closed.wait(.015):
            with self.lock:
                if self.owner and time.monotonic() >= self.expires:
                    self.end()

    def post(self, path):
        try:
            return self.console.post(path)[0] == 200
        except Exception:
            return False

    def end(self, emergency=False):
        if self.owner:
            self.owner = None
            self.post("/bench?op=release&token=" + self.handle + "&why=released")
            emergency = True
        if emergency and self.manual:
            self.post("/input?a=STOP")
        for client in self.clients.values():
            client["tickets"].clear()

    def read(self):
        # Never put image/model reads or Talk checks on the watchdog lock.
        with self.reader:
            now = time.monotonic()
            if now - self.read_at >= .035 or self.snapshot is None:
                try:
                    blocked = self.busy()
                    state = self.source.read()
                except Exception:
                    blocked, state = True, dict(live=False, image=None)
                self.snapshot = now, state, blocked
                self.read_at = now
            return self.snapshot

    def view(self, key, client, snap, now):
        started, state, blocked = snap
        age = state.get("age_ms")
        valid = (state.get("live") and state.get("image") and type(age) in (float, int)
                 and 0 <= age < 280 and started + (280-age)/1000 > now)
        binding = state.get("session"), state.get("arm")
        frame = (binding[0], state.get("seq"))
        if frame != self.frame:
            self.frame, self.frame_at = frame, started
        valid = valid and type(frame[1]) is int and now - self.frame_at < .28
        ready = bool(valid and self.manual and not blocked and state.get("manual_hold") is True
                     and state.get("bench") is True and all(type(v) is int and v >= 0 for v in binding))
        if not ready or binding != self.binding:
            self.end()
            self.binding = binding
        other = self.owner is not None and self.owner != key
        ticket = ""
        if ready and not other:
            ticket = secrets.token_urlsafe(16)
            tickets = client["tickets"]
            tickets[ticket] = min(started + .25, self.frame_at + .28, started + (280-age)/1000)
            if len(tickets) > 5:
                del tickets[next(iter(tickets))]
        out = dict(state, drive=bool(ticket), busy=other, ticket=ticket,
                   reason="" if ready else "仅观察 · 驾驶条件未满足")
        # The browser subtracts the entire poll round trip and decode time.
        out["ticket_ms"] = int((tickets[ticket]-now)*1000) if ticket else 0
        if not valid:
            out.update(live=False, image=None, model={})
        else:
            # The frame's age when this answer leaves, not when the shared cached snapshot was read.
            out["age_ms"] = int(age + (now-started)*1000)
        return 200, out

    def route(self, path, key, data):
        start = time.monotonic_ns()
        with self.lock:
            now = time.monotonic()
            if self.closed.is_set():
                return 403, {"error": "closed"}
            if path == "/login" and data is not None:
                self.failures = [at for at in self.failures if now-at < 60]
                if len(self.failures) >= 6:
                    return 429, {"error": "wait"}
                if not secrets.compare_digest(self.code.encode(), str(data.get("code")).encode(errors="replace")):
                    self.failures.append(now)
                    return 401, {"error": "code"}
                self.clients = {k: c for k, c in self.clients.items() if c["until"] > now}
                if len(self.clients) >= 12:
                    return 429, {"error": "full"}
                key = secrets.token_urlsafe(32)
                self.clients[key] = dict(until=now+300, last=0, tickets={})
                return 200, dict(token=key)
            client = self.clients.get(key)
            if not client or client["until"] <= now:
                return 401, {"error": "auth"}
            client["until"] = now+300
            if path == "/logout" and data is not None:
                if key == self.owner:
                    self.end()
                del self.clients[key]
                return 200, {}
            if path == "/drive" and data is not None:
                return self.drive(key, client, data, start)
            if path != "/state" or data is not None:
                return 404, {"error": "path"}
        self.read()
        with self.lock:
            if key not in self.clients:
                return 409, {"error": "expired"}
            # Another poll may have replaced the snapshot while this one waited for the lock (e.g.
            # behind a drive POST). Answer with the newest, never the older: a 409 here made the
            # driver's own page drop its picture and release a valid hold.
            return self.view(key, client, self.snapshot, time.monotonic())

    def drive(self, key, client, data, start):
        op, gesture, action = data.get("op"), data.get("gesture"), data.get("action")
        now = time.monotonic()
        if self.owner and now >= self.expires:
            self.end()
        if op == "stop":
            self.end(emergency=True)
            return 200, {}
        if type(gesture) is not int or not 0 < gesture < 2**53:
            return 400, {"error": "gesture"}
        if op == "up":
            if gesture >= client["last"]:
                client["last"] = gesture
                if self.owner == key:
                    self.end()
            return 200, {}
        down = op == "down" and gesture > client["last"]
        # A hold overtaking its down must also fence that late down.
        client["last"] = max(client["last"], gesture)
        hold = (op == "hold" and self.owner == key and gesture == self.gesture and action == self.action)
        deadline = client["tickets"].get(str(data.get("ticket")), 0)
        if (not self.manual or action not in ACTIONS or now >= deadline
                or not (hold or (down and not self.owner))):
            if self.owner == key:
                self.end()
            return 409, {"error": "released"}
        session, arm = self.binding
        if down:
            self.owner, self.gesture, self.action, self.handle = key, gesture, action, str(uuid.uuid4())
        args = f"&token={self.handle}&session={session}&arm={arm}&t={start}"
        # A ticket authorizes this request only. Do not truncate the dead-man
        # interval of an accepted hold to the residual age of its picture.
        self.expires = start / 1e9 + LEASE
        if ((down and not self.post("/bench?op=begin&a=" + action + args))
                or self.closed.is_set() or time.monotonic() >= min(deadline, self.expires)
                or not self.post("/bench?op=hold" + args)):
            self.end()
            return 409, {"error": "refused"}
        return 200, {}


class WebPage:
    """One HTTPS lifetime per visible Deck page. Certificate generation off the Home thread."""
    def __init__(self, home, busy):
        self.server = None
        self.failed = False
        self.lock = threading.Lock()
        self.done = False
        self.last_poll = time.monotonic()
        threading.Thread(target=self.open, args=(home, busy), daemon=True).start()

    def open(self, home, busy):
        try:
            import tinyrover_service as service
            import tinyrover_station as station
            from tinyrover_drive_panel import Console
            from tinyrover_web_data import Source
            root = service.store(home)
            address = station.bind_address(station.wifi_address())

            def blocked():
                return self.done or busy() or time.monotonic() - self.last_poll > 1

            server = WebConsole(Source(home, root), Console(root), manual=station.manual_hold(),
                                busy=blocked).start(address)
        except Exception:
            self.failed = True
            return
        with self.lock:
            if not self.done:
                self.server = server
                return
        server.close()

    def close(self):
        with self.lock:
            self.done = True
            if self.server:
                self.server.close()

    def render(self, put, say, c):
        s = self.server
        put(100, 252, say("tr_web"), 30, c["ink"], 60)
        if not s:
            put(100, 340, say("tr_web_error") if self.failed else "…", 23, c["muted"], 65)
            return
        put(100, 320, s.url, 32, c["accent"], 60)
        put(100, 392, say("tr_web_code") + "  " + s.code, 36, c["ink"], 50)
        put(100, 484, say("tr_web_check"), 21, c["muted"], 80)
        for i in range(2):
            put(100, 528 + 38*i, s.fingerprint[32*i:32*i+32], 22, c["ink"], 40)
        put(100, 662, say("tr_web_close"), 22, c["muted"], 75)
