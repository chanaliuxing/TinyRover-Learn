#!/usr/bin/env python3
"""Developer tool (not shipped): regenerate the TinyRover pins Home ships under deckai-linux/tinyrover/.

    py deckai-linux/tinyrover_pin_tool.py lock   --report <pip --report json> --out deckai-linux/tinyrover/lock.json
    py deckai-linux/tinyrover_pin_tool.py source --repo <TinyRover-Learn checkout> --out deckai-linux/tinyrover/source.json
    py deckai-linux/tinyrover_pin_tool.py patch  --repo <checkout> --branch deck-native --out deckai-linux/tinyrover/deck-native.patch

The pip report comes from a resolve-only run for the Deck's interpreter (no wheel is downloaded):

    py -m pip install --dry-run --ignore-installed --report report.json --only-binary=:all: \
        --platform manylinux2014_x86_64 --platform manylinux_2_17_x86_64 --platform manylinux_2_27_x86_64 \
        --platform manylinux_2_28_x86_64 --python-version 3.13 --implementation cp --abi cp313 \
        --target <empty dir> tensorflow==2.20.0 keras==3.16.0 numpy==2.2.6 Pillow==11.3.0 \
        opencv-python-headless==4.12.0.88 aiohttp==3.14.5
"""
import argparse
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tarfile
import urllib.request

from tinyrover_service import COMMIT, PINNED, PYTHON_TAG, WHEEL_HOST


def lock(report, out):
    rows = []
    for item in json.loads(Path(report).read_text(encoding="utf-8"))["install"]:
        info = item["download_info"]
        url = info["url"]
        name, version = item["metadata"]["name"], item["metadata"]["version"]
        sha = info["archive_info"]["hashes"]["sha256"]
        meta = json.load(urllib.request.urlopen(f"https://pypi.org/pypi/{name}/{version}/json", timeout=30))
        size = next(u["size"] for u in meta["urls"] if u["url"] == url or u["digests"]["sha256"] == sha)
        rows.append({"name": name, "version": version, "file": url.rsplit("/", 1)[1], "url": url,
                     "size": size, "sha256": sha})
    rows.sort(key=lambda r: r["name"].lower())
    top = {r["name"].lower(): r["version"] for r in rows}
    for name, version in PINNED.items():
        if top.get(name.lower()) != version:
            raise SystemExit(f"report does not pin {name}=={version}")
    if any(not r["url"].startswith(f"https://{WHEEL_HOST}/") for r in rows):
        raise SystemExit("every wheel must come from " + WHEEL_HOST)
    data = {"schema": 1, "python": PYTHON_TAG, "platform": "manylinux_x86_64", "pinned": PINNED, "wheels": rows}
    Path(out).write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps({"wheels": len(rows), "download_bytes": sum(r["size"] for r in rows)}))


def source(repo, out):
    raw = subprocess.run(["git", "-C", repo, "-c", "core.autocrlf=false", "archive", "--format=tar", COMMIT], check=True,
                         stdout=subprocess.PIPE).stdout
    files = []
    with tarfile.open(fileobj=io.BytesIO(raw)) as tar:
        if tar.pax_headers.get("comment") != COMMIT:
            raise SystemExit("archive comment is not the pinned commit")
        for member in tar.getmembers():
            if member.isfile():
                data = tar.extractfile(member).read()
                files.append({"path": member.name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                              "mode": "0755" if member.mode & 0o111 else "0644"})
    files.sort(key=lambda f: f["path"])
    data = {"schema": 1, "repo": "chanaliuxing/TinyRover-Learn", "commit": COMMIT, "files": files}
    Path(out).write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps({"files": len(files), "bytes": sum(f["size"] for f in files)}))


def patch(repo, branch, out):
    text = subprocess.run(["git", "-C", repo, "-c", "core.autocrlf=false", "diff", "--no-color", "--no-ext-diff",
                           "--full-index", COMMIT, branch, "--"], check=True, stdout=subprocess.PIPE).stdout
    Path(out).write_bytes(text.replace(b"\r\n", b"\n"))
    print(json.dumps({"sha256": hashlib.sha256(text.replace(b"\r\n", b"\n")).hexdigest(), "bytes": len(text)}))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("lock")
    a.add_argument("--report", required=True)
    a.add_argument("--out", required=True)
    b = sub.add_parser("source")
    b.add_argument("--repo", required=True)
    b.add_argument("--out", required=True)
    c = sub.add_parser("patch")
    c.add_argument("--repo", required=True)
    c.add_argument("--branch", required=True)
    c.add_argument("--out", required=True)
    args = p.parse_args()
    if args.cmd == "lock":
        lock(args.report, args.out)
    elif args.cmd == "source":
        source(args.repo, args.out)
    else:
        patch(args.repo, args.branch, args.out)


if __name__ == "__main__":
    main()
