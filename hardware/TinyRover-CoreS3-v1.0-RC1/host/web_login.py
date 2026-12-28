"""Password for opening the page from other devices at home. Plain HTTP: for a trusted home Wi-Fi only.

The password is set on this computer's own page and only its scrypt hash is kept, in a private file.
Until then other devices get nothing. A new password logs every device out.

    python web_login.py FILE        makes a password, keeps its hash in FILE and prints it this once

FILE is web-login.json in the console's data folder. The running console takes it at once.
"""
import asyncio
import hashlib
import hmac
import json
import os
import secrets
import time

COOKIE, DAYS = "tinyrover", 30
TRIES, WAIT_S = 5, 60

LOGIN = """<!doctype html><html lang="zh-CN"><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>TinyRover</title><style>body{max-width:360px;margin:18vh auto;padding:0 20px;background:#10191e;color:#e6eff1;font:17px system-ui}
input,button{box-sizing:border-box;width:100%;min-height:52px;margin:8px 0;padding:0 14px;border-radius:12px;border:1px solid #40535d;background:#17262d;color:inherit;font:inherit}
button{background:#65e1bc;color:#10191e;font-weight:600}p{color:#ffcf86}</style>
<h2>TinyRover</h2>FORM</html>"""
FORM = """<form method=post action=/login><label>密码<input type=password name=password autocomplete=current-password required autofocus></label>
<button>登录</button></form><p role=alert>NOTE</p>"""


def digest(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)


class Login:
    def __init__(self, path):
        self.path, self.saved, self.stamp = path, None, None
        self.failed = {}                # address: [tries, time of the last one]
        self.one = asyncio.Lock()       # a guess costs time and memory: one at a time
        self.refresh()

    def refresh(self):
        """Take a password that `python web_login.py FILE` wrote while this runs. An unreadable file lets nobody in."""
        try:
            stamp = self.path.stat().st_mtime_ns
            if stamp != self.stamp:
                self.stamp, self.saved = stamp, None
                self.saved = {k: bytes.fromhex(v) for k, v in json.loads(self.path.read_text()).items()}
        except FileNotFoundError:
            self.saved = self.stamp = None
        except (OSError, ValueError, AttributeError, TypeError):
            self.saved = None

    @property
    def ready(self):
        return self.saved is not None

    async def set(self, password):
        if not 6 <= len(password) <= 128:
            return False
        salt = secrets.token_bytes(16)
        new = dict(salt=salt, hash=await asyncio.to_thread(digest, password, salt), key=secrets.token_bytes(32))
        temp = self.path.with_suffix(".new")
        temp.unlink(missing_ok=True)
        with open(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            f.write(json.dumps({k: v.hex() for k, v in new.items()}))
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, self.path)
        self.saved, self.stamp = new, self.path.stat().st_mtime_ns
        self.failed.clear()
        return True

    def wait(self, address):
        tries, last = self.failed.get(address, (0, 0))
        return max(0, int(last + WAIT_S - time.monotonic()) + 1) if tries >= TRIES else 0

    async def check(self, password, address):
        """A new cookie value, or None."""
        if not self.ready or self.wait(address) or len(password) > 128:
            return None
        async with self.one:
            if self.wait(address):      # others from there failed while this one waited
                return None
            saved = self.saved
            good = hmac.compare_digest(await asyncio.to_thread(digest, password, saved["salt"]), saved["hash"])
            if good and saved is self.saved:
                self.failed.pop(address, None)
                return self.cookie(int(time.time()) + DAYS * 86400)
            tries, last = self.failed.pop(address, (0, 0))
            if tries >= TRIES:          # the wait is over: one more chance at a time
                tries = TRIES - 1
            self.failed[address] = (tries + 1, time.monotonic())
            while len(self.failed) > 256:
                self.failed.pop(next(iter(self.failed)))
            return None

    def cookie(self, until):
        return f"{until}." + hmac.new(self.saved["key"], str(until).encode(), "sha256").hexdigest()

    def valid(self, cookie):
        until = (cookie or "").partition(".")[0]
        return bool(self.ready and until.isascii() and until.isdigit() and len(until) < 12 and int(until) > time.time()
                    and hmac.compare_digest(cookie.encode(), self.cookie(int(until)).encode()))

    def page(self, note=""):
        return LOGIN.replace("FORM", FORM.replace("NOTE", note) if self.ready else
                             "<p>还没有设密码。请先在运行小车服务的那台电脑上打开小车网页，设好密码。</p>")


def main(path):
    os.umask(0o077)
    letters = "abcdefghjkmnpqrstuvwxyz23456789"         # none that look alike
    password = "".join(secrets.choice(letters) for _ in range(12))
    if not asyncio.run(Login(path).set(password)):
        raise SystemExit("not set")
    print(password)


if __name__ == "__main__":
    import sys
    from pathlib import Path
    main(Path(sys.argv[1]))
