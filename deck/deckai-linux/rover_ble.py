"""Pair the CoreS3 with this Deck over Bluetooth: tap, compare one number, confirm.

The CoreS3's SETUP screen offers service 72dc0001 with characteristic 72dc0004 (firmware Setup.h; host/provision.py is
the same client on a computer), readable and writable only on an authenticated link. It takes "!" (start) and then
"SSID\\npassword\\nIPv4\\nkey\\n" in chunks of 19 bytes, and answers "saved" before it restarts onto the home Wi-Fi.

The Deck has its own address, the station's key and, when NetworkManager lets this user read it, the active Wi-Fi. When
it does not, or the CoreS3 (2.4 GHz only) cannot join that Wi-Fi, SSID and password both go empty: the CoreS3 keeps the
Wi-Fi it has stored, or answers "invalid" when it has none. Both screens show the same six digits and the owner confirms
on both. Nothing is sent unless the owner confirmed that number here, so a device that copies the service UUID gets
neither the Wi-Fi password nor the key. No secret is logged, saved or put on screen; a failure is one category word.
"""
import asyncio
import re
import subprocess
from threading import Event, Thread
from time import monotonic

SERVICE = "72dc0001-27f3-42ad-b2ec-c4fb01388ca1"
CHARACTERISTIC = "72dc0004-27f3-42ad-b2ec-c4fb01388ca1"
AGENT_PATH = "/org/deckai/RoverAgent"
CHUNK = 19
FIND_SECONDS, PAIR_SECONDS, GATT_SECONDS = 30, 45, 25
BLUEZ, OBJECTS = "org.bluez", "org.freedesktop.DBus.ObjectManager"
ADAPTER, DEVICE, AGENT = BLUEZ + ".Adapter1", BLUEZ + ".Device1", BLUEZ + ".Agent1"
MANAGER, GATT = BLUEZ + ".AgentManager1", BLUEZ + ".GattCharacteristic1"
PROPERTIES = "org.freedesktop.DBus.Properties"
DECLINED = {"AuthenticationFailed", "AuthenticationRejected", "AuthenticationCanceled", "AuthenticationTimeout"}


def muse_pairing():
    """Muse pairing has the adapter (muse_link.bt_priority_active): no scan, no connect until it ends."""
    try:
        from muse_link import bt_priority_active
    except ImportError:             # a Home without Muse
        return False
    return bt_priority_active()


class PairError(Exception):
    """args[0]: wifi, band, address, bluetooth, not_found, old_firmware, declined, link, refused, no_wifi."""


class BusError(Exception):
    pass


# ---------------------------------------------------------------- what the Deck already knows

def nmcli(*args, run=subprocess.run, wait=8):
    try:
        out = run(["/usr/bin/nmcli", "--colors", "no", "--wait", str(wait), "-e", "no", *args],
                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=wait + 5,
                  check=True).stdout
        return out.decode("utf-8")
    except (OSError, UnicodeDecodeError, subprocess.SubprocessError):
        raise PairError("wifi") from None


def wifi(run=subprocess.run):
    """(SSID, password) of the Deck's active personal Wi-Fi, when the CoreS3 (2.4 GHz only) can join it."""
    uuid = None
    for row in nmcli("-t", "-f", "TYPE,UUID", "connection", "show", "--active", run=run).splitlines():
        kind, _, value = row.partition(":")
        if kind == "802-11-wireless" and re.fullmatch(r"[0-9a-f-]{36}", value):
            uuid = value
            break
    if uuid is None:
        raise PairError("wifi")

    def field(name, *secret):
        text = nmcli(*secret, "-g", name, "connection", "show", "uuid", uuid, run=run)
        return text[:-1] if text.endswith("\n") else text
    ssid = field("802-11-wireless.ssid")
    if field("802-11-wireless-security.key-mgmt") not in ("wpa-psk", "sae"):
        raise PairError("wifi")
    password = field("802-11-wireless-security.psk", "--show-secrets")
    if not 1 <= len(ssid.encode()) <= 32 or not 8 <= len(password.encode()) <= 63 or "\n" in ssid + password:
        raise PairError("wifi")
    for rescan in ("no", "yes"):
        rows = nmcli("-t", "-f", "FREQ,SSID", "device", "wifi", "list", "--rescan", rescan, run=run, wait=20)
        for row in rows.splitlines():
            freq, _, name = row.partition(":")
            if name == ssid and re.fullmatch(r"24\d\d MHz", freq):
                return ssid, password
    raise PairError("band")


def credentials(run=subprocess.run):
    """The Deck's Wi-Fi, or two empty values: the CoreS3 keeps the one it has stored."""
    try:
        return wifi(run)
    except PairError:
        return "", ""


def payload(ssid, password, address, key):
    if not re.fullmatch(r"[0-9a-f]{32}", key) or not re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", address or ""):
        raise PairError("address")
    if bool(ssid) != bool(password):
        raise PairError("wifi")
    return "".join(part + "\n" for part in (ssid, password, address, key)).encode()


def ready_line(run=subprocess.run, probe=None):
    """One line at Home start: can this Deck pair by itself? No name, address or secret."""
    network = "ok" if any(credentials(run)) else "stored"   # stored: the CoreS3 keeps the Wi-Fi it has
    try:
        radio = asyncio.run((probe or probe_adapter)())
    except Exception as exc:  # noqa: BLE001 - a category for the journal
        radio = type(exc).__name__.lower()
    return f"DECKAI_ROVER_PAIR_READY wifi={network} bluetooth={radio}"


# ---------------------------------------------------------------- BlueZ

class Bluez:
    def __init__(self):
        from bluetooth_vendor import open_bus
        from dbus_next import BusType, Message, MessageType, Variant
        self.Message, self.MessageType, self.Variant = Message, MessageType, Variant
        self.bus = open_bus(bus_type=BusType.SYSTEM)
        self.owner = self.adapter = ""
        self.device = None
        self.compare = lambda number, answer: answer(False)   # shows the number; answer(True) once the owner confirms
        self.confirmed = self.old = False

    async def call(self, path, interface, member, signature="", body=None, timeout=8, destination=BLUEZ):
        reply = await asyncio.wait_for(self.bus.call(self.Message(
            destination=destination, path=path, interface=interface, member=member, signature=signature,
            body=body or [])), timeout)
        if reply.message_type == self.MessageType.ERROR:
            raise BusError(str(reply.error_name).rpartition(".")[2])
        return reply.body

    async def quiet(self, *args, **kw):
        try:
            return await self.call(*args, **kw)
        except (BusError, TimeoutError, EOFError, OSError):
            return None

    async def objects(self):
        found, = await self.call("/", OBJECTS, "GetManagedObjects")
        return {path: {name: {k: v.value for k, v in props.items()} for name, props in rows.items()}
                for path, rows in found.items()}

    async def open(self):
        await asyncio.wait_for(self.bus.connect(), 5)
        self.owner, = await self.call("/org/freedesktop/DBus", "org.freedesktop.DBus", "GetNameOwner", "s", [BLUEZ],
                                      destination="org.freedesktop.DBus")
        adapters = sorted(p for p, rows in (await self.objects()).items() if ADAPTER in rows)
        if not adapters:
            raise PairError("bluetooth")
        self.adapter = adapters[0]
        self.bus.add_message_handler(self.agent)

    async def powered(self):
        return (await self.objects()).get(self.adapter, {}).get(ADAPTER, {}).get("Powered") is True

    async def power(self, on):
        await self.call(self.adapter, PROPERTIES, "Set", "ssv", [ADAPTER, "Powered", self.Variant("b", on)])

    def agent(self, message):
        """Only our own device, only number comparison; every other pairing method is refused."""
        if (message.message_type != self.MessageType.METHOD_CALL or message.path != AGENT_PATH
                or message.interface != AGENT):
            return None
        if message.sender == self.owner:
            if message.member in ("Release", "Cancel"):
                return self.Message.new_method_return(message)
            if message.body[:1] == [self.device]:
                if message.member == "RequestConfirmation":
                    loop = asyncio.get_running_loop()

                    def answer(yes):          # from the UI thread
                        loop.call_soon_threadsafe(self.confirm, message, yes)
                    self.compare(f"{message.body[1]:06}", answer)
                    return True               # answered later
                if message.member == "RequestPasskey":
                    self.old = True           # firmware from before number comparison
        return self.Message.new_error(message, "org.bluez.Error.Rejected", "declined")

    def confirm(self, message, yes):
        self.confirmed = bool(yes)
        self.bus.send(self.Message.new_method_return(message) if yes else
                      self.Message.new_error(message, "org.bluez.Error.Rejected", "declined"))

    async def find(self, stop):
        """The nearest CoreS3 on its SETUP screen (advertising the service now)."""
        for path, rows in (await self.objects()).items():   # an entry left by an earlier try
            if SERVICE in rows.get(DEVICE, {}).get("UUIDs", ()) and path.startswith(self.adapter + "/"):
                await self.quiet(self.adapter, ADAPTER, "RemoveDevice", "o", [path])
        await self.call(self.adapter, ADAPTER, "SetDiscoveryFilter", "a{sv}",
                        [{"Transport": self.Variant("s", "le"), "UUIDs": self.Variant("as", [SERVICE])}])
        await self.call(self.adapter, ADAPTER, "StartDiscovery")
        try:
            until = monotonic() + FIND_SECONDS
            while monotonic() < until and not stop.is_set():
                if muse_pairing():
                    raise PairError("busy")     # the finally below stops the discovery
                near = [(rows[DEVICE]["RSSI"], path) for path, rows in (await self.objects()).items()
                        if path.startswith(self.adapter + "/") and SERVICE in rows.get(DEVICE, {}).get("UUIDs", ())
                        and "RSSI" in rows[DEVICE]]
                if near:
                    return max(near)[1]
                await asyncio.sleep(0.4)
            raise PairError("not_found")
        finally:
            await self.quiet(self.adapter, ADAPTER, "StopDiscovery")

    async def authenticate(self):
        await self.call("/org/bluez", MANAGER, "RegisterAgent", "os", [AGENT_PATH, "KeyboardDisplay"])
        for attempt in range(3):
            try:
                await self.call(self.device, DEVICE, "Pair", timeout=PAIR_SECONDS)
                break
            except TimeoutError:
                raise PairError("link") from None
            except BusError as exc:
                if self.old:
                    raise PairError("old_firmware") from None
                if self.confirmed or exc.args[0] in DECLINED:
                    raise PairError("declined") from None
                if attempt == 2:       # the radio link dropped before any number was shown
                    raise PairError("link") from None
                await asyncio.sleep(1)
        if not self.confirmed:         # paired without the number: not the screen the owner is looking at
            raise PairError("declined")

    async def write(self, data):
        until = monotonic() + GATT_SECONDS
        path = None
        while path is None:
            objects = await self.objects()
            if objects.get(self.device, {}).get(DEVICE, {}).get("ServicesResolved"):
                path = next((p for p, rows in objects.items() if p.startswith(self.device + "/")
                             and rows.get(GATT, {}).get("UUID") == CHARACTERISTIC), None)
            if path is None:
                if monotonic() >= until:
                    raise PairError("link")
                await asyncio.sleep(0.3)
        for chunk in [b"!"] + [data[i:i + CHUNK] for i in range(0, len(data), CHUNK)]:
            await self.call(path, GATT, "WriteValue", "aya{sv}", [chunk, {"type": self.Variant("s", "request")}])
        answer, = await self.call(path, GATT, "ReadValue", "a{sv}", [{}])
        if bytes(answer) == b"invalid" and data.startswith(b"\n\n"):
            raise PairError("no_wifi")
        if bytes(answer) != b"saved":
            raise PairError("refused")

    async def close(self):
        from bluetooth_vendor import close_bus
        try:
            if self.device:
                await self.quiet(self.device, DEVICE, "CancelPairing")
                await self.quiet(self.adapter, ADAPTER, "RemoveDevice", "o", [self.device])
            await self.quiet("/org/bluez", MANAGER, "UnregisterAgent", "o", [AGENT_PATH])
        finally:
            await close_bus(self.bus)


async def probe_adapter():
    bluez = Bluez()
    try:
        await bluez.open()
        return "on" if await bluez.powered() else "off"
    except PairError:
        return "missing"
    finally:
        await bluez.close()


async def provision(data, say, stop, compare):
    if muse_pairing():
        raise PairError("busy")
    bluez = Bluez()
    was_on = True
    try:
        try:
            await bluez.open()
            was_on = await bluez.powered()
            if not was_on:
                await bluez.power(True)
        except (BusError, OSError, EOFError, TimeoutError):
            raise PairError("bluetooth") from None
        try:
            bluez.compare = compare
            bluez.device = await bluez.find(stop)
            say("pairing")
            await bluez.authenticate()
            say("sending")
            await bluez.write(data)
        except (BusError, OSError, EOFError, TimeoutError):
            raise PairError("link") from None
    finally:
        try:
            if not was_on and bluez.adapter:
                if bluez.device:
                    await bluez.quiet(bluez.adapter, ADAPTER, "RemoveDevice", "o", [bluez.device])
                    bluez.device = None
                await bluez.power(False)
        except (BusError, OSError, EOFError, TimeoutError):
            pass
        await bluez.close()


# ---------------------------------------------------------------- one run, off the UI thread

class Pairing:
    """state: searching, pairing, compare (number is set), sending, saved or failed_<category>."""

    def __init__(self, reveal, credentials=credentials, send=provision, emit=None):
        self.reveal, self.credentials, self.send = reveal, credentials, send
        self.emit = emit or (lambda text: print(text, flush=True))
        self.state, self.number, self.answer = "searching", "", None
        self.stop = Event()
        self.thread = Thread(target=self.run, daemon=True, name="deckai-rover-pair")

    def start(self):
        self.thread.start()
        return self

    @property
    def busy(self):
        return self.state in ("searching", "pairing", "compare", "sending")

    def say(self, state):
        self.state = state

    def compare(self, number, answer):
        if self.stop.is_set():
            return answer(False)
        self.number, self.answer = number, answer
        self.state = "compare"

    def confirm(self, yes):
        """The owner's tap on this screen."""
        answer, self.answer = self.answer, None
        if answer is not None:
            self.state = "pairing"
            try:
                answer(yes)
            except RuntimeError:   # that attempt has just ended
                pass

    def run(self):
        try:
            key, address = self.reveal()
            asyncio.run(self.send(payload(*self.credentials(), address, key), self.say, self.stop, self.compare))
            result = "saved"
        except PairError as exc:
            result = "failed_" + exc.args[0]
        except Exception as exc:  # noqa: BLE001 - the gate refused, or something unexpected: never a traceback
            result = "failed_link"
            self.emit(f"DECKAI_ROVER_PAIR error={type(exc).__name__}")
        self.number, self.answer = "", None
        self.state = result
        self.emit(f"DECKAI_ROVER_PAIR result={result}")

    def close(self):
        self.stop.set()
        self.confirm(False)
