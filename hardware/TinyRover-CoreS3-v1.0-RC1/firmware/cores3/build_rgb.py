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

# The wake name of a build with --voice: github.com/espressif/esp-sr v1.7.1 (8ed7b711), for Espressif chips only.
SR_FILES = {
    "LICENSE":
        "7d916fb00bc0742c47cafb0d0144b67f826d76779730b1cb8796045ea6ba1b9a",
    "include/esp32s3/esp_wn_iface.h":
        "ade1d875587b1b64187373c9d71f2884388c882c8b56e4bc24059e6640b64c29",
    "lib/esp32s3/libwakenet.a":
        "def41e81c18e39ced27061e07763819a3334446e2f2ac445be2132ead38952dc",
    "lib/esp32s3/libhufzip.a":
        "0930fdbccb46ff20e2e81367c2e2d6399971a3b7881413efa440ab92d308ca64",
    "lib/esp32s3/libdl_lib.a":
        "5109a41ce5fda9da1cef81b309ab08cfc4cc3c90c210cf7558fed80037ec77d5",
    "lib/esp32s3/libc_speech_features.a":
        "544acd5c4e1da0200b3b90981dd068ac8aee077809ba2217c6a94616cef20cde",
    "model/wakenet_model/wn9_jarvis_tts/_MODEL_INFO_":
        "ee752fe7bd3eaa78b94e723a4782c2000014508848a53e31222ebe52be2d7970",
    "model/wakenet_model/wn9_jarvis_tts/wn9_index":
        "c5557ca5d1ec6943540a6abbb3ea235a693f4637369f92e873ff566b73a61cfd",
    "model/wakenet_model/wn9_jarvis_tts/wn9_data":
        "221e5d90fb5ce2d14e851f4c9affc0271c5b02e55a10deb671a4243d3ccdcc3f",
}


def wake_model(sr, tmp):
    """Compiler and linker flags for the name's library, its model packed into the program (Wake.h)."""
    for name, digest in SR_FILES.items():
        if hashlib.sha256((sr / name).read_bytes()).hexdigest() != digest:
            raise SystemExit(f"unexpected esp-sr file: {name}")
    work, libs = Path(tmp) / "esp-sr", []
    work.mkdir()
    for name in SR_FILES:                       # copies: a path with spaces would break the flags
        (work / Path(name).name).write_bytes((sr / name).read_bytes())
        if name.endswith(".a"):
            libs.append(str(work / Path(name).name))
    lines = []
    for symbol, name in (("wakeIndex", "wn9_index"), ("wakeData", "wn9_data"), ("wakeInfo", "_MODEL_INFO_")):
        lines += [f'asm(".pushsection .rodata.{symbol},\\"a\\"\\n.balign 16\\n.global {symbol}\\n{symbol}:\\n"',
                  f'    ".incbin \\"{work / name}\\"\\n.byte 0\\n.balign 4\\n.popsection");',
                  f'extern "C" const char {symbol}[];',
                  f"constexpr unsigned {symbol}Size = {(work / name).stat().st_size};"]
    (work / "wake_model.inc").write_text("\n".join(lines) + "\n")
    return f"-I{work}", libs, work / "LICENSE"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jpeg-zip", type=Path, required=True)
    parser.add_argument("--version", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--config-file", type=Path)
    parser.add_argument("--host", type=ipaddress.IPv4Address, help="optional private LAN override")
    parser.add_argument("--experimental-guide-tof1", action="store_true",
                        help="ONLY for the supervised front-ToF board without sonar. Requires matching host and calibration.")
    parser.add_argument("--voice", action="store_true", help="microphone, loudspeaker and the name Jarvis, see docs/Voice.md")
    parser.add_argument("--esp-sr", type=Path, help="checkout of esp-sr v1.7.1, for --voice")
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
    if args.voice != bool(args.esp_sr):
        parser.error("--voice and --esp-sr belong together")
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
        if args.experimental_guide_tof1:
            flags += " -DTINYROVER_GUIDE=1 -DTINYROVER_GUIDE_TOF1=1"
        if args.host:
            flags += f' -DTINYROVER_HOST_OVERRIDE="{args.host}"'
        libraries = [f"{library}/lib/esp32s3/libesp_new_jpeg.a"]
        if args.voice:
            include, more, sr_license = wake_model(args.esp_sr, tmp)
            flags += f" -DTINYROVER_VOICE {include}"
            libraries += more
        if args.voice_host:
            flags += f' -DTINYROVER_VOICE_HOST="{args.voice_host}"'
        cmd = ["arduino-cli", "compile"]
        if args.config_file:
            cmd.extend(["--config-file", str(args.config_file)])
        subprocess.run(cmd + ["--fqbn", "esp32:esp32:m5stack-cores3",
            "--build-property", "compiler.cpp.extra_flags=" + flags,
            "--build-property", "build.extra_libs=" + " ".join(libraries),
            "--build-property", "compiler.c.elf.extra_flags=-Wl,--wrap=xTaskCreatePinnedToCore",
            "--jobs", "5", "--output-dir", str(args.output), str(sketch)], check=True)
        (args.output / "ESPRESSIF-JPEG-LICENSE.txt").write_bytes((library / "LICENSE").read_bytes())
        if args.voice:
            (args.output / "ESPRESSIF-SR-LICENSE.txt").write_bytes(sr_license.read_bytes())


if __name__ == "__main__":
    main()
