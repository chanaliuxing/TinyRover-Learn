"""rover_ble: which Wi-Fi goes to the CoreS3, and the digits rule. The radio path runs in the VM (tools/rover_ble_vm.py)."""
import asyncio
import subprocess
from types import SimpleNamespace
import unittest
import unittest.mock

import rover_ble as R

UUID = "0123abcd-0000-4000-8000-0123456789ab"


def nm(ssid="Home net", psk="pass word", mgmt="wpa-psk", rows=("5180 MHz:Home net", "2437 MHz:Home net"), late=()):
    calls = []

    def run(cmd, **_kw):
        calls.append(cmd)
        text = " ".join(cmd)
        if "--active" in cmd:
            out = f"802-3-ethernet:{UUID[::-1]}\n802-11-wireless:{UUID}\n"
        elif "wifi list" in text:
            out = "\n".join(rows if "no" in cmd[-1:] else late or rows) + "\n"
        else:
            out = {"802-11-wireless.ssid": ssid, "802-11-wireless-security.key-mgmt": mgmt,
                   "802-11-wireless-security.psk": psk}[cmd[cmd.index("-g") + 1]] + "\n"
        return SimpleNamespace(stdout=out.encode())
    run.calls = calls
    return run


class Wifi(unittest.TestCase):
    def reason(self, run):
        with self.assertRaises(R.PairError) as caught:
            R.wifi(run)
        return caught.exception.args[0]

    def test_active_personal_network_seen_on_2_4_ghz(self):
        self.assertEqual(R.wifi(nm()), ("Home net", "pass word"))
        self.assertEqual(R.wifi(nm(rows=("5180 MHz:Home net",), late=("2412 MHz:Home net",))), ("Home net", "pass word"))
        self.assertEqual(R.wifi(nm(ssid=" a:b\\c ", rows=("2412 MHz: a:b\\c ",))), (" a:b\\c ", "pass word"))

    def test_refusals(self):
        self.assertEqual(self.reason(nm(rows=("5180 MHz:Home net", "2412 MHz:Other"))), "band")
        for bad in (dict(mgmt="wpa-eap"), dict(mgmt=""), dict(psk=""), dict(psk="a" * 64), dict(ssid="x" * 33)):
            self.assertEqual(self.reason(nm(**bad)), "wifi")
        self.assertEqual(self.reason(lambda *a, **k: (_ for _ in ()).throw(subprocess.CalledProcessError(4, "nmcli"))),
                         "wifi")

    def test_only_the_password_query_asks_for_secrets(self):
        run = nm()
        R.wifi(run)
        self.assertEqual([c[c.index("-g") + 1] for c in run.calls if "--show-secrets" in c], ["802-11-wireless-security.psk"])

    def test_payload(self):
        self.assertEqual(R.payload("s", "p", "10.0.0.11", "a" * 32), b"s\np\n10.0.0.11\n" + b"a" * 32 + b"\n")
        for address, key in ((None, "a" * 32), ("10.0.0.11", "A" * 32)):
            with self.assertRaises(R.PairError):
                R.payload("s", "p", address, key)
        self.assertEqual(R.payload("", "", "10.0.0.11", "a" * 32), b"\n\n10.0.0.11\n" + b"a" * 32 + b"\n")
        for one in (("s", ""), ("", "p")):
            with self.assertRaises(R.PairError):
                R.payload(*one, "10.0.0.11", "a" * 32)

    def test_unreadable_or_5_ghz_wifi_sends_both_empty(self):
        self.assertEqual(R.credentials(nm()), ("Home net", "pass word"))
        for run in (nm(psk=""), nm(mgmt="wpa-eap"), nm(rows=("5180 MHz:Home net",))):
            self.assertEqual(R.credentials(run), ("", ""))
        sent = []

        async def send(data, *_args):
            sent.append(data)
        pairing = R.Pairing(lambda: ("a" * 32, "10.0.0.11"), lambda: R.credentials(nm(psk="")), send, emit=str)
        pairing.run()
        self.assertEqual((pairing.state, sent), ("saved", [b"\n\n10.0.0.11\n" + b"a" * 32 + b"\n"]))

    def test_ready_line(self):
        async def probe():
            return "on"
        self.assertEqual(R.ready_line(nm(), probe), "DECKAI_ROVER_PAIR_READY wifi=ok bluetooth=on")
        self.assertEqual(R.ready_line(nm(psk=""), probe), "DECKAI_ROVER_PAIR_READY wifi=stored bluetooth=on")

    def test_invalid_means_no_stored_wifi_only_for_the_empty_pair(self):
        def outcome(data, answer):
            bluez = object.__new__(R.Bluez)
            bluez.device, bluez.Variant = "/d", lambda _kind, value: value
            writes = []

            async def objects():
                return {"/d": {R.DEVICE: {"ServicesResolved": True}}, "/d/c": {R.GATT: {"UUID": R.CHARACTERISTIC}}}

            async def call(_path, _interface, member, _signature="", body=None, **_kw):
                if member == "ReadValue":
                    return [answer]
                writes.append(body[0])
            bluez.objects, bluez.call = objects, call
            try:
                asyncio.run(bluez.write(data))
                result = "saved"
            except R.PairError as exc:
                result = exc.args[0]
            self.assertEqual((writes[0], b"".join(writes[1:])), (b"!", data))
            return result
        empty, full = (R.payload(*pair, "10.0.0.11", "a" * 32) for pair in (("", ""), ("net", "password")))
        self.assertEqual([outcome(empty, b"saved"), outcome(empty, b"invalid"), outcome(empty, b"receiving"),
                          outcome(full, b"invalid")], ["saved", "no_wifi", "refused", "refused"])


class MusePairingFirst(unittest.TestCase):
    """The owner's rule: while Muse pairs, the rover neither scans nor connects; it fails as "busy" and can retry."""

    def test_no_rover_pairing_starts_while_muse_pairs(self):
        R.muse_pairing = lambda: True
        self.addCleanup(setattr, R, "muse_pairing", MusePairingFirst.real)
        with unittest.mock.patch.object(R, "Bluez", side_effect=AssertionError("opened the bus")):
            with self.assertRaisesRegex(R.PairError, "busy"):
                asyncio.run(R.provision(b"", print, None, None))

    def test_a_running_scan_stops_when_muse_starts_pairing(self):
        calls, marks = [], iter([False, True])
        R.muse_pairing = lambda: next(marks)
        self.addCleanup(setattr, R, "muse_pairing", MusePairingFirst.real)
        bluez = R.Bluez.__new__(R.Bluez)
        bluez.adapter, bluez.Variant = "/org/bluez/hci0", lambda *a: a

        async def call(_path, _interface, member, *_a, **_k):
            calls.append(member)

        async def objects():
            return {}
        bluez.call, bluez.quiet, bluez.objects = call, call, objects
        with self.assertRaisesRegex(R.PairError, "busy"):
            asyncio.run(bluez.find(SimpleNamespace(is_set=lambda: False)))
        self.assertEqual(calls, ["SetDiscoveryFilter", "StartDiscovery", "StopDiscovery"])


MusePairingFirst.real = staticmethod(R.muse_pairing)


if __name__ == "__main__":
    unittest.main()
