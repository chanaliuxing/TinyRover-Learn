"""BLE provisioning for the CoreS3 SETUP screen."""

import asyncio, getpass
from bleak import BleakClient, BleakScanner
from pathlib import Path


async def main():
    key = Path(".rover-key").read_text().strip()
    data = (
        "\n".join(
            [
                input("SSID: "),
                getpass.getpass("Home Wi-Fi password: "),
                input("Host IPv4: ").strip(),
                key,
            ]
        )
        + "\n"
    ).encode()
    dev = await BleakScanner.find_device_by_name(
        input("Device Rover-XXXX: ").strip(), timeout=12
    )
    if not dev:
        raise RuntimeError("Not found")
    char = "72dc0004-27f3-42ad-b2ec-c4fb01388ca1"
    async with BleakClient(dev, timeout=50) as c:
        await c.read_gatt_char(char)
        for chunk in [b"!"] + [data[i : i + 19] for i in range(0, len(data), 19)]:
            await c.write_gatt_char(char, chunk, response=True)
        print((await c.read_gatt_char(char)).decode())


if __name__ == "__main__":
    asyncio.run(main())
