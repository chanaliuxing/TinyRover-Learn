"""Invented status messages only. No images, service, or actual recordings."""
import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sim"))
from roam_pauses import analyse, sealed, MASK


def row(ms, active="STOP", run=1, age=20, **more):
    e = dict(type="state", ms=ms & MASK, active=active, epoch="fixture", session=1,
             id=7, start=600, end=1000 if active == "STOP" else 0, last="F", mode="ROAM",
             front=[-1, (ms-age) & MASK], front_status=2, rear=[-1, (ms-10) & MASK], rear_status=4,
             roam=dict(run=run, at=500, phase=1, speed=400, why=""))
    e.update(more)
    return e


def stretch(action="F"):
    return [row(950, "F"), row(1010), row(1160),
            row(1230, action, start=1200, end=1000, id=8, last=action)]


def exit_row(why):
    return row(1300, mode="LOCK", roam=dict(run=1, at=500, why=why))


class Pauses(unittest.TestCase):
    def test_renewal_stop_payload_is_not_a_relay_release(self):
        result = analyse([row(800, "F"), dict(type="cmd", action="STOP", seq=1, ms=120000),
                          dict(type="ack", result="holding"), row(920, "F")])
        self.assertEqual(result, dict(forward_forward=[], forward_back=[], between_runs_ms=[],
                                      exits={"unknown": 1}, missing=0))

    def test_gate_edges_not_duration_or_speed(self):
        rows = stretch("FR")
        rows[1].update(type="frame", fresh="fresh", gap=0, duration=0, why="link_timeout")
        r = analyse(rows)
        self.assertEqual(r["forward_forward"], [dict(last_push_ms=400, off_ms=200, observed="coast_possible")])
        self.assertEqual(r["exits"], {"unknown":1})
        rows[1]["roam"]["speed"] = 0
        self.assertEqual(analyse(rows)["forward_forward"][0]["observed"], "unknown")

    def test_front_to_back_and_sensor_evidence(self):
        for patch, hint in (({}, "unknown"), ({"rear_status":-1}, "range_invalid"),
                            ({"front":[900,790]}, "range_expired"), ({"rear":[900,790]}, "range_expired"),
                            ({"front":[900,791]}, "unknown"), ({"front":[900,1011]}, "unknown")):
            rows = stretch("BL")
            rows[1].update(patch)
            r = analyse(rows)
            self.assertEqual(r["forward_back"], [dict(last_push_ms=400, off_ms=200, observed=hint)])
            self.assertFalse(r["forward_forward"])

    def test_missing_or_ambiguous_edge_never_fills_a_gap(self):
        rows = stretch()
        for bad in (rows[::3], rows[:2], [rows[0],dict(rows[1],gap=1),*rows[2:]],
                    [*rows[:3],dict(rows[3], id=9)], [*rows[:3],dict(rows[3],start=950)],
                    [rows[0], dict(rows[1],ms=1300), *rows[2:]]):
            result = analyse(bad)
            self.assertFalse(result["forward_forward"])
            self.assertGreater(result["missing"], 0)
        self.assertRaises(ValueError, analyse, [*rows,dict(rows[0],session=2)])

    def test_sparse_open_fixture_edges_alone_do_not_prove_a_pause(self):
        # Original V36 synthetic open edges, without intermediate statuses.
        result = analyse([row(603, "F", start=603), row(1239, start=603, end=1239),
                          row(2001, "F", id=8, start=2001, end=1239)])
        self.assertFalse(result["forward_forward"])
        self.assertGreater(result["missing"], 0)

    def test_wrap_and_exit_requires_a_matching_post_run_report(self):
        rows = stretch()
        for e in rows:
            for k in ("ms","start","end"):
                e[k] = (e[k] - 1100) & MASK
            for k in ("front","rear"):
                e[k][1] = (e[k][1]-1100) & MASK
        self.assertEqual(analyse(rows)["forward_forward"][0]["off_ms"], 200)
        end = exit_row("link_timeout")
        r = analyse(stretch()+[end,end])
        self.assertEqual(r["exits"], {"link_timeout":1})
        end["roam"]["at"] += 1
        self.assertEqual(analyse(stretch()+[end])["exits"], {"unknown":1})

    def test_nonstop_wait_is_host_time_only(self):
        rows = [dict(type="nonstop_start",gesture=1), *stretch(), exit_row("range_lost"),
                dict(type="roam_end",gesture=1,why="ended",logged_ns=1000000000),
                dict(type="roam_start",gesture=2,ms=120000,logged_ns=7000000000),
                row(7900, "F", run=2)]
        result = analyse(rows)
        self.assertEqual(result["between_runs_ms"], [6000])
        self.assertEqual(result["exits"], {"range_lost":1,"unknown":1})
        self.assertFalse(analyse(rows[1:])["between_runs_ms"])
        self.assertFalse(analyse(rows[:-1])["between_runs_ms"])

    def test_late_markers_and_impossible_exit_are_unknown(self):
        result = analyse([dict(type="nonstop_start", gesture=1), *stretch(),
                          dict(exit_row("link_timeout"), ms=700),
                          row(7900, "F", run=2),
                          dict(type="roam_end", gesture=1, logged_ns=1000000000),
                          dict(type="roam_start", gesture=2, logged_ns=7000000000)])
        self.assertFalse(result["between_runs_ms"])
        self.assertEqual(result["exits"], {"unknown":2})
        self.assertGreater(result["missing"], 0)

    def test_seal_and_private_output(self):
        with TemporaryDirectory() as d:
            folder = Path(d)
            rows = [*stretch(), exit_row("private")]
            (folder/"events.jsonl").write_text("\n".join(map(json.dumps,rows)))
            self.assertRaises(ValueError, sealed, folder)
            (folder/"EXPERIENCE_CLOSED").touch()
            result = sealed(folder)
            self.assertNotIn("private", json.dumps(result))
            self.assertNotIn("fixture", json.dumps(result))
            self.assertEqual(result["exits"], {"unknown":1})
