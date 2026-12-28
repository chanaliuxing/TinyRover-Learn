"""Kinds of pictures: what happened before a knock is never taken for ordinary driving or standing."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOST = Path(__file__).resolve().parent.parent / "host"
sys.path.insert(0, str(HOST))
from photo_kinds import kinds    # noqa: E402


def recording(folder, knock=20_000):
    """60 s, five pictures a second: stands 10 s, drives 40 s with a knock, stands 10 s."""
    folder.mkdir()
    with open(folder / "events.jsonl", "w") as f:
        for i in range(300):
            at = i * 200
            hit = int(knock is not None and knock <= at < knock + 600)
            f.write(json.dumps(dict(type="frame", seq=i + 1, capture_us=at * 1000, logged_ns=(at + 5) * 10**6, hit=hit, tilt=0,
                                    active="F" if 10_000 <= at < 50_000 else "STOP", why="impact" if hit else "ready")) + "\n")
            (folder / f"{i + 1}.jpg").write_bytes(b"x" * 10)
        f.write('{"type":"frame","seq":99')
    (folder / "DONE").touch()
    return folder


class Kinds(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = Path(t.name)

    def of(self, parts):
        return {s: p["kind"] for p in parts for s in range(p["first"], p["last"] + 1)}

    def test_each_picture_has_one_kind_and_the_knock_is_kept(self):
        parts = kinds(recording(self.d / "1"))
        k = self.of(parts)
        self.assertEqual(sorted(k), list(range(1, 301)))
        event = [p for p in parts if p["kind"] == "event"]
        self.assertEqual((event[0]["first"], event[-1]["last"], event[0]["before"]), (86, 106, 100))
        self.assertEqual((k[10], k[295], k[255]), ("stand", "stand", "drive"))
        compare = sum(v == "compare" for v in k.values())
        self.assertTrue(30 <= compare <= 66, compare)
        self.assertFalse([s for s, v in k.items() if v == "compare" and not 40 <= s <= 262])
        self.assertNotIn("event", self.of(kinds(recording(self.d / "2", None))).values())

    def test_the_end_of_a_recording_without_done_is_a_lost_link(self):
        d = recording(self.d / "1", None)
        (d / "DONE").unlink()
        self.assertEqual(kinds(d)[-1], dict(first=285, last=300, kind="event", why="link_timeout", before=300))

    def test_the_command_writes_all_but_the_newest_and_deletes_nothing(self):
        for n in "123":
            recording(self.d / n)
        exam = self.d.parent / (self.d.name + "-exam.txt")
        self.addCleanup(exam.unlink)
        run = lambda: subprocess.run([sys.executable, "-B", str(HOST / "photo_kinds.py"), str(self.d), "--exam", str(exam), "--write"],
                                     capture_output=True, text=True)
        exam.write_text("7\n")
        self.assertNotEqual(run().returncode, 0)
        self.assertFalse(list(self.d.glob("*/kinds.json")))
        exam.write_text("2\n")
        self.assertEqual(run().returncode, 0)
        self.assertEqual(sorted(p.parent.name for p in self.d.glob("*/kinds.json")), ["1", "2"])
        two = json.loads((self.d / "2/kinds.json").read_text())
        self.assertEqual((two["exam"], two["parts"]), (True, [dict(first=1, last=300, kind="exam")]))
        self.assertEqual(len(list(self.d.glob("*/*.jpg"))), 900)


if __name__ == "__main__":
    unittest.main()
