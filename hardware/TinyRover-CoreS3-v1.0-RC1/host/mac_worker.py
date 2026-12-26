"""Mac learning subprocess. Files and stdin only, no rover or control connection."""

import json
import os
from pathlib import Path
import sys
import time

from policy import canon
from train import save


def cycle(root):
    from donkey_queue import VisualQueue
    from donkey_replay import dataset, inspection

    data = root / "episodes"
    queue = VisualQueue(root / "visual.sqlite")
    status = root / "status.json"
    try:
        planned = {"old": set(), "new": set()}
        roles = {}
        for done in sorted(data.glob("*/DONE")):
            manifest = json.loads((done.parent / "run.json").read_bytes())
            role = manifest.get("route_role", manifest["split"])
            if role == "bench":
                continue
            group = manifest["group"]
            if roles.setdefault(group, role) != role:
                raise ValueError("route overlap")
            if role in planned:
                planned[role].add(group)
        routes = {k: sorted(v) for k, v in planned.items()}
        train, holdout = dataset(data)
        info = inspection(train, holdout)
        info.update(groups=len({r["group"] for r in train}), routes=routes)
        save(status, dict(info, status="checking"))
        if not all(routes.values()):
            result = dict(status="need_routes")
        else:
            result = queue.submit(data, routes, follow_latest=True)
        while queue.db.execute(
            "SELECT 1 FROM visual_jobs WHERE receipt IS NULL"
        ).fetchone():
            save(status, dict(info, status="training"))
            queue.work(data)
        if result.get("job"):
            result = queue.status(result["job"])
            if result.get("artifacts"):
                report = json.loads(
                    queue.db.execute(
                        "SELECT body FROM visual_artifacts WHERE job=? AND name='report.json'",
                        (result["job"],),
                    ).fetchone()[0]
                )
                result["scores"] = {
                    part: {
                        name: [score["correct"], score["n"], score["missed_stop"]]
                        for name, score in scores.items()
                    }
                    for part, scores in report["by_route"].items()
                }
        passing = queue.shadow_jobs()
        if passing:
            queue.stage_shadow(passing[-1], root / "ready")
            save(root / "candidate.json", dict(job=passing[-1]))
        result.update(info)
        result["generation"] = queue.db.execute(
            "SELECT count(*) FROM visual_jobs"
        ).fetchone()[0]
        save(status, result)
        return result
    finally:
        queue.close()


def shadow(bundle):
    from donkey_shadow import load_bundle, observe

    provenance, model = load_bundle(bundle)
    import numpy as np
    from donkey_replay import IMAGE_SIZE

    model(
        {"img_in": np.zeros((1, *IMAGE_SIZE[::-1], 3), dtype=np.float32)},
        training=False,
    )

    class Frame:
        def state(self):
            return {
                "frame": dict(
                    self.meta,
                    age_upper_ns=self.meta["age_upper_ns"]
                    + time.monotonic_ns()
                    - self.meta["ingress_ns"],
                )
            }

        def image(self):
            return self.meta["seq"], self.pic

    frame = Frame()
    print(json.dumps(dict(ready=provenance["job"])), flush=True)
    previous = None
    for line in sys.stdin.buffer:
        frame.meta = json.loads(line)
        frame.pic = sys.stdin.buffer.read(frame.meta["size"])
        previous, event = observe(frame, model, previous)
        print(canon(event).decode(), flush=True)


if __name__ == "__main__":
    os.umask(0o077)
    root = Path(sys.argv[2])
    if sys.argv[1] == "shadow":
        shadow(root)
    elif sys.argv[1] == "cycle":
        try:
            cycle(root)
        except Exception as exc:
            save(root / "status.json", dict(status="error", error=type(exc).__name__))
            raise
