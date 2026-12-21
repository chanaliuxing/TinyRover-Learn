"""Build and operate a local, network-isolated TinyRover vision watcher."""

import argparse
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile

PACKAGE = Path(__file__).resolve().parents[1]
REPO = PACKAGE.parents[1]
PACKAGE_FROM_REPO = PACKAGE.relative_to(REPO).as_posix()
OWNER = "org.tinyrover.runtime"
REVISION = "org.tinyrover.revision"


def docker(*args, **kwargs):
    return subprocess.run(["docker", *args], check=True, **kwargs)


def container(name, root):
    ids = docker("container", "ls", "-aq", "--filter", f"name=^/{name}$",
                 capture_output=True, text=True).stdout.split()
    if not ids:
        return None
    info = json.loads(docker("inspect", ids[0], capture_output=True, text=True).stdout)[0]
    if info["Config"]["Labels"].get(OWNER) != str(root):
        raise ValueError(f"container {name} belongs to another runtime")
    return info


def source_snapshot(root):
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=REPO, text=True).strip()
    target = root / f"source-{revision}"
    if not target.exists():
        with tempfile.TemporaryDirectory(dir=root) as temp:
            unpacked = Path(temp) / "source"
            unpacked.mkdir()
            with subprocess.Popen(["git", "archive", revision], cwd=REPO, stdout=subprocess.PIPE) as archive:
                subprocess.run(["tar", "-xf", "-", "-C", str(unpacked)], stdin=archive.stdout, check=True)
                if archive.wait():
                    raise RuntimeError("unable to archive committed TinyRover source")
            unpacked.rename(target)
    return revision, target


def start(args, root, info):
    captures = args.captures.resolve(strict=True)
    if not captures.is_dir():
        raise ValueError("captures must be a directory")
    state = root / "state"
    if captures == state or captures.is_relative_to(state) or state.is_relative_to(captures):
        raise ValueError("captures and writable watcher state must be separate")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    state.mkdir(exist_ok=True, mode=0o700)
    route_file = state / "routes.json"
    if not route_file.exists():
        routes = (args.routes.read_text() if args.routes else
                  '{"old":["heldout-old"],"new":["heldout-new"]}\n')
        json.loads(routes)
        with route_file.open("x") as output:
            output.write(routes)
    revision, snapshot = source_snapshot(root)
    image_id = docker("image", "inspect", args.image, "--format", "{{.Id}}",
                      capture_output=True, text=True).stdout.strip()
    if info:
        mounts = {entry["Destination"]: entry["Source"] for entry in info["Mounts"]}
        same = info["Image"] == image_id and mounts == {
            "/repo": str(snapshot), "/captures": str(captures), "/output": str(state),
        }
        if same:
            if not info["State"]["Running"]:
                docker("start", args.name)
            return
        if info["State"]["Running"]:
            raise ValueError("stop the watcher before switching its source, image or capture directory")
        docker("rm", args.name)
    docker(
        "run", "-d", "--name", args.name, "--network", "none", "--restart", "unless-stopped",
        "--user", f"{os.getuid()}:{os.getgid()}", "--log-opt", "max-size=1m", "--log-opt", "max-file=2",
        "--label", f"{OWNER}={root}", "--label", f"{REVISION}={revision}",
        "--mount", f"type=bind,source={snapshot},target=/repo,readonly",
        "--mount", f"type=bind,source={captures},target=/captures,readonly",
        "--mount", f"type=bind,source={state},target=/output",
        image_id, "python", f"/repo/{PACKAGE_FROM_REPO}/host/donkey_queue.py",
        "--db", "/output/training.sqlite", "watch", "--data", "/captures",
        "--routes", "/output/routes.json", "--scratch", "/output",
        "--shadow-ready", "/output/shadow-ready",
    )


def status(root, info):
    if info is None:
        return {"service": "missing"}
    result = dict(service=info["State"]["Status"], restart_count=info["RestartCount"],
                  revision=info["Config"]["Labels"][REVISION])
    path = root / "state" / "training.sqlite"
    if path.is_file():
        with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
            try:
                pending, finished = db.execute("""
                    SELECT count(*)-count(receipt), count(receipt) FROM visual_jobs
                """).fetchone()
            except sqlite3.OperationalError as error:
                if "no such table" not in str(error):
                    raise
            else:
                result.update(pending=pending, finished=finished)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, default=Path.home() / ".tinyrover-vision")
    parser.add_argument("--name", default="tinyrover-vision")
    sub = parser.add_subparsers(dest="command", required=True)
    build = sub.add_parser("build")
    build.add_argument("--image", default="tinyrover-donkey-replay")
    build.add_argument("--platform")
    acceptance = sub.add_parser("acceptance")
    acceptance.add_argument("--image", default="tinyrover-donkey-replay")
    acceptance.add_argument("--platform")
    launch = sub.add_parser("start")
    launch.add_argument("--image", default="tinyrover-donkey-replay")
    launch.add_argument("--captures", type=Path, required=True)
    launch.add_argument("--routes", type=Path, help="seed the route plan on first start")
    for command in ("status", "logs", "restart", "stop"):
        sub.add_parser(command)
    args = parser.parse_args()
    root = args.runtime.expanduser().resolve()
    if args.command == "build":
        platform = ["--platform", args.platform] if args.platform else []
        with (PACKAGE / "Dockerfile.donkey").open("rb") as dockerfile:
            docker("build", *platform, "-t", args.image, "-", stdin=dockerfile)
        return
    if args.command == "acceptance":
        platform = ["--platform", args.platform] if args.platform else []
        docker("run", "--rm", "--network", "none", *platform,
               "--mount", f"type=bind,source={REPO},target=/repo,readonly",
               args.image, "sh", "-ec",
               'for test in test_capture.py bench.py test_donkey_replay.py '
               'test_donkey_shadow.py donkey_queue.py donkey_software_loop.py; '
               'do python "$1/$test"; done', "acceptance", f"/repo/{PACKAGE_FROM_REPO}/tests")
        return
    info = container(args.name, root)
    if args.command == "start":
        start(args, root, info)
    elif args.command == "status":
        print(json.dumps(status(root, info), sort_keys=True))
    elif info is None:
        parser.error("vision watcher is missing")
    elif args.command == "logs":
        docker("logs", "--tail", "60", args.name)
    else:
        docker(args.command, "-t", "10", args.name)


if __name__ == "__main__":
    main()
