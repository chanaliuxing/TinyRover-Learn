#!/usr/bin/env python3
"""A fake CoreS3 SETUP screen on a virtual radio (Google bumble over /dev/vhci), for rover_ble in a VM.

    sudo VENV/bin/python tools/rover_ble_vm.py compare|blank|decline|timeout|drop|old|rogue|silent [...]

BlueZ gets one virtual controller; the peripheral on the other mirrors the CoreS3's SETUP: no bonding, one
authenticated characteristic, "!" resets, "saved" then a restart 1.6 s later. It prints one JSON line per event with
the number it shows and the SHA-256 of what arrived (VM values only).
compare: number comparison, confirmed on its screen; a Wi-Fi is stored. blank: the same with none stored. decline: the
owner taps Cancel there. timeout: nobody taps there for 25 s. drop: the link is lost while the number is shown. old:
the firmware that shows a fixed PIN. rogue: copies the service UUID and pairs without any number. silent: a radio
nobody answers on. Only compare and blank may receive a byte. Several names play one after another on the same BlueZ
adapter, as on a real Deck; a line on stdin ends the current one.
"""
import asyncio
import hashlib
import json
import sys

from bumble.controller import Controller
from bumble.device import Device
from bumble.gatt import Characteristic, CharacteristicValue, Service
from bumble.core import AdvertisingData, PhysicalTransport, UUID
from bumble.hci import Address, LeFeatureMask
from bumble.host import Host
from bumble.link import LocalLink
from bumble.pairing import PairingConfig, PairingDelegate
from bumble.transport import open_transport


def say(**event):
    print(json.dumps(event), flush=True)


class Link(LocalLink):
    """bumble 0.0.236 labels LE data with the sender's random (scanning) address even when it connected with its public
    one, as BlueZ does; the receiver then drops every packet. Label it with the connection's own address."""

    def send_acl_data(self, sender_controller, destination_address, transport, data):
        connection = sender_controller.le_connections.get(destination_address)
        receiver = self.find_le_controller(destination_address)
        if transport != PhysicalTransport.LE or connection is None or receiver is None:
            return super().send_acl_data(sender_controller, destination_address, transport, data)
        asyncio.get_running_loop().call_soon(receiver.on_link_acl_data, connection.self_address, transport, data)


async def main():
    async with await open_transport("vhci") as hci:
        link = Link()
        bluez = Controller("bluez", host_source=hci.source, host_sink=hci.sink, link=link,
                           public_address="02:00:00:00:00:01")
        # With these features Linux waits for LE Enhanced Connection Complete, which bumble never sends: its command
        # queue, and so a disconnect, would hang for 20 s.
        bluez.le_features &= ~(LeFeatureMask.LL_PRIVACY | LeFeatureMask.LE_EXTENDED_ADVERTISING)
        for kind in sys.argv[1:]:
            await rover(kind, link)
        if len(sys.argv) > 2:
            await line()


async def line():
    await asyncio.get_running_loop().run_in_executor(None, sys.stdin.readline)


async def rover(kind, link):
    """One CoreS3, until it restarts or a line on stdin takes it away."""
    rogue = kind == "rogue"
    if kind == "silent":
        say(event="silent")
        return await line()
    radio = Controller("rover", link=link, public_address="02:00:00:00:00:02")
    host = Host()
    host.controller = radio
    device = Device(name="Rover-VM01", address=Address("F0:F1:F2:F3:F4:F5"), host=host)
    got, value = bytearray(), [b"ready"]
    stored = [] if kind == "blank" else [b"Stored net", b"stored pass", b"10.0.0.1", b"0" * 32]

    def config():
        return hashlib.sha256(b"\n".join(stored)).hexdigest()[:12] if stored else "none"

    def write(_connection, chunk):
        chunk = bytes(chunk)
        say(event="write", bytes=len(chunk))
        if chunk == b"!":
            got.clear()
            value[0] = b"ready"
            return
        got.extend(chunk)
        value[0] = b"receiving"
        parts = bytes(got).split(b"\n")
        if got.endswith(b"\n") and len(parts) == 5:
            keep = not parts[0] and not parts[1]          # both empty: the stored Wi-Fi stays
            wifi = stored[:2] if keep else parts[:2]
            good = bool(wifi and wifi[0]) and 8 <= len(wifi[1]) <= 63 and len(parts[3]) == 32
            before = config()
            if good:
                stored[:] = wifi + parts[2:4]
            value[0] = b"saved" if good else b"invalid"
            say(event=value[0].decode(), sha256=hashlib.sha256(bytes(got)).hexdigest(), wifi="kept" if keep else "new",
                ssid=stored[0].decode() if stored else None, config=[before, config()])

    class Screen(PairingDelegate):
        def __init__(self, connection):
            self.connection = connection
            super().__init__({"rogue": PairingDelegate.NO_OUTPUT_NO_INPUT, "old": PairingDelegate.DISPLAY_OUTPUT_ONLY
                              }.get(kind, PairingDelegate.DISPLAY_OUTPUT_AND_YES_NO_INPUT))

        async def generate_passkey(self):
            return 123456

        async def compare_numbers(self, number, digits):
            say(event="number", value=f"{number:06}")
            if kind == "drop":
                await self.connection.disconnect()
            await asyncio.sleep(25 if kind == "timeout" else 1)
            say(event="answer", yes=kind in ("compare", "blank"))
            return kind in ("compare", "blank")
    device.pairing_config_factory = lambda c: PairingConfig(sc=True, mitm=not rogue, bonding=False,
                                                           delegate=Screen(c))
    open_ = Characteristic.READABLE | Characteristic.WRITEABLE
    locked = Characteristic.READ_REQUIRES_AUTHENTICATION | Characteristic.WRITE_REQUIRES_AUTHENTICATION
    device.add_service(Service(UUID("72dc0001-27f3-42ad-b2ec-c4fb01388ca1"), [Characteristic(
        "72dc0004-27f3-42ad-b2ec-c4fb01388ca1", Characteristic.Properties.READ | Characteristic.Properties.WRITE,
        open_ if rogue else open_ | locked, CharacteristicValue(read=lambda _c: value[0], write=write))]))
    device.advertising_data = bytes(AdvertisingData([
        (AdvertisingData.FLAGS, bytes([6])),
        (AdvertisingData.COMPLETE_LIST_OF_128_BIT_SERVICE_CLASS_UUIDS,
         bytes(UUID("72dc0001-27f3-42ad-b2ec-c4fb01388ca1")))]))
    device.scan_response_data = bytes(AdvertisingData([(AdvertisingData.COMPLETE_LOCAL_NAME, b"Rover-VM01")]))

    def connected(connection):
        say(event="connected")
        connection.on("disconnection", lambda _reason: say(event="disconnected"))
    device.on("connection", connected)
    await device.power_on()
    await device.start_advertising(auto_restart=True)
    say(event="advertising", kind=kind)
    taken = asyncio.create_task(line()) if len(sys.argv) > 2 else None
    while value[0] != b"saved" and not (taken and taken.done()):
        await asyncio.sleep(0.2)
    if value[0] == b"saved":
        await asyncio.sleep(1.6)
        say(event="restart")
    if taken:
        await taken
    await device.stop_advertising()
    for connection in list(device.connections.values()):
        await connection.disconnect()
    await asyncio.sleep(0.2)
    await device.stop_advertising()       # auto_restart began again after the disconnect
    link.remove_controller(radio)


asyncio.run(main())
