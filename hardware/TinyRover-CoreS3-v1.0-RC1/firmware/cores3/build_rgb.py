"""Build a signed-OTA-capable RGB app. No upload or device access."""
import argparse
import hashlib
import ipaddress
import os
from pathlib import Path
import subprocess
import tempfile
import zipfile

# Espressif component registry, esp_new_jpeg 1.0.2 for ESP32-S3.
DIGEST = "7d80c5f055fc327b588c7b30e4c081f5be42c06e890f705d52657c65c9679f50"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jpeg-zip", type=Path, required=True)
    parser.add_argument("--version", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--config-file", type=Path)
    parser.add_argument("--host", type=ipaddress.IPv4Address, help="optional private LAN override")
    parser.add_argument("--voice", action="store_true", help="microphone and loudspeaker, see docs/Voice.md")
    parser.add_argument("--voice-host", type=ipaddress.IPv4Address, help="voice gateway, when not the console's host")
    args = parser.parse_args()
    os.umask(0o077)
    if not 0 < args.version <= 0xffffffff:
        parser.error("invalid version")
    for host in (args.host, args.voice_host):
        if host and (not host.is_private or host.is_loopback or host.is_unspecified):
            parser.error("expected LAN host")
    if args.voice_host and not args.voice:
        parser.error("--voice-host needs --voice")
    sketch = Path(__file__).resolve().parent / "TinyRover"
    if not (sketch / "OtaPublic.h").is_file():
        parser.error("generate the local trust anchor with rover_ota.py init-public")
    if hashlib.sha256(args.jpeg_zip.read_bytes()).hexdigest() != DIGEST:
        parser.error("unexpected JPEG component archive")
    with tempfile.TemporaryDirectory(prefix="rover-jpeg-") as tmp:
        library = Path(tmp) / "esp_new_jpeg"
        if any(c.isspace() for c in tmp):
            parser.error("use a TMPDIR without spaces")
        with zipfile.ZipFile(args.jpeg_zip) as z:
            for name in ("include/esp_jpeg_enc.h", "include/esp_jpeg_common.h",
                         "include/esp_jpeg_version.h", "lib/esp32s3/libesp_new_jpeg.a", "LICENSE"):
                z.extract("esp_new_jpeg/" + name, tmp)
        flags = (f"-DTINYROVER_BODY_CALIBRATION -DTINYROVER_RGB_STREAM -DTINYROVER_FAST_RGB "
                 f"-I{library}/include -DTINYROVER_OTA_VERSION={args.version}")
        if args.host:
            flags += f' -DTINYROVER_HOST_OVERRIDE="{args.host}"'
        if args.voice:
            flags += " -DTINYROVER_VOICE"
        if args.voice_host:
            flags += f' -DTINYROVER_VOICE_HOST="{args.voice_host}"'
        cmd = ["arduino-cli", "compile"]
        if args.config_file:
            cmd.extend(["--config-file", str(args.config_file)])
        subprocess.run(cmd + ["--fqbn", "esp32:esp32:m5stack-cores3",
            "--build-property", "compiler.cpp.extra_flags=" + flags,
            "--build-property", f"build.extra_libs={library}/lib/esp32s3/libesp_new_jpeg.a",
            "--build-property", "compiler.c.elf.extra_flags=-Wl,--wrap=xTaskCreatePinnedToCore",
            "--jobs", "5", "--output-dir", str(args.output), str(sketch)], check=True)
        (args.output / "ESPRESSIF-JPEG-LICENSE.txt").write_bytes((library / "LICENSE").read_bytes())


if __name__ == "__main__":
    main()
