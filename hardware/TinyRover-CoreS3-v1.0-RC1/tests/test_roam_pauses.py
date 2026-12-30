"""Invented status messages only. No images, service, or actual recordings."""
import json
import builtins
import io
from unittest.mock import patch
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
from roam_pauses import analyse, sealed, MASK, publish, summary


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
        self.assertEqual(result["uncertain"], [1,0,0])
        self.assertEqual({k:v for k,v in result.items() if k not in ("ends","back","gate","uncertain")}, dict(forward_forward=[], forward_back=[], between_runs_ms=[],
                                      exits={"unknown": 1}, missing=0, sensor=[2,0,0,0]))

    def test_initial_rest_and_interrupted_mode_do_not_invent_edges(self):
        self.assertEqual(analyse([row(180000, start=0, end=0)])["missing"], 0)
        rows = stretch()
        rows.insert(2, row(1100, mode="LOCK", roam={}))
        self.assertRaises(ValueError, analyse, rows)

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
            self.assertEqual(r["forward_back"], [dict(last_push_ms=400, off_ms=200, observed=hint, why="unknown")])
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

    def test_turn_reason_must_match_the_two_actual_legs(self):
        rows = stretch("B")
        rows[1]["rear"][1] = 790
        for code, label in ((1,"near"), (10,"seenAhead"), (9,"bumped"), (2,"stood"), (3,"unknown")):
            rows[-1]["roam"].update(phase=2, legs=[[7,1,0,600,1000,300,code],[8,2,0,1200,0,0,0]])
            answer = analyse(rows)
            self.assertEqual(answer["forward_back"][0]["why"], label)
            self.assertEqual(summary(answer)["sensor"], [4,1,0,0])
            self.assertEqual(summary(answer)["expired"], [0,1])
        f, b = rows[-1]["roam"]["legs"]
        f[-1] = 1
        for a, i, v in ((b,0,9), (f,3,1100), (f,4,800), (b,3,1300), (b,1,1), (f,6,99), (b,4,1250)):
            old, a[i] = a[i], v
            self.assertEqual(summary(analyse(rows))["why"], [0,0,0,0,1])
            a[i] = old

    def test_six_leg_window_starting_forward_and_late_fill(self):
        legs = [[n,1,0,1000+n*100,1100+n*100,0,3] for n in range(1,9)]
        late = row(2000, roam=dict(run=1, at=500, phase=0, legs=legs[2:]))
        earlier = row(1700, roam=dict(run=1, at=500, phase=0, legs=legs[:6]))
        self.assertEqual(summary(analyse([late]))["uncertain"], [1,0,0])
        for rows in ([late, earlier], [earlier, late, late]):
            data = summary(analyse(rows))
            self.assertEqual(data["uncertain"], [0,0,0])
            self.assertEqual(data["ends"], [0]*5)

    def test_middle_gap_once_per_run_and_numbering_restarts(self):
        def window(first, last, run=1):
            at = run * 5000
            legs = [[n,1,0,at+n*100,at+n*100+100,0,4] for n in range(first,last+1)]
            return row(at+last*100+100, roam=dict(run=run,at=at,phase=0,legs=legs))
        head, tail, fill = window(1,6), window(9,14), window(5,10)
        def missing(*events):
            return summary(analyse(events))["uncertain"][0]
        self.assertEqual(missing(head,tail,tail), 1)
        self.assertEqual(missing(head,tail,fill,tail), 0)
        self.assertEqual(missing(head,tail,window(1,6,2)), 1)
        self.assertEqual(missing(head,tail,window(5,10,2)), 2)
        self.assertEqual(missing(head,window(1,6,2)), 0)

    def test_empty_startup_table_is_not_a_missing_leg(self):
        rest = row(800, start=0, end=0, roam=dict(run=1, at=500, phase=0, legs=[]))
        back = row(1800, "B", start=1750, roam=dict(run=1, at=500, phase=2,
                   legs=[[1,1,0,1100,1500,0,1],[2,2,0,1700,0,0,0]]))
        for rows in ([rest, back], [back, rest]):
            data = summary(analyse(rows))
            self.assertEqual(data["uncertain"], [0,0,0])
            for field in ("ends", "back", "gate"):
                self.assertEqual(data[field], [1,0,0,0,0])
        for bad in (dict(rest, ms=1600), dict(rest, roam=dict(run=1, at=500, phase=0)),
                    dict(rest, roam=dict(run=1, at=500, phase=1, legs=[]))):
            self.assertEqual(summary(analyse([bad,back]))["uncertain"], [1,0,0])

    def test_leg_end_then_back_then_gate_without_observed_stop(self):
        f = [1,1,0,600,1000,300,2]
        b = [2,2,0,1200,0,0,0]
        end = row(1050, roam=dict(run=1, at=500, phase=0, legs=[f]))
        entered = row(1210, roam=dict(run=1, at=500, phase=2, legs=[f,b]))
        request = dict(entered, active="BR", ms=1280, id=8, start=1250)
        for rows, counts in (([end],[1,0,0]), ([entered],[1,1,0]), ([request],[1,1,1]),
                             ([request,end,request,entered],[1,1,1]),
                             ([dict(request,start=950)],[1,1,0])):
            data = summary(analyse(rows))
            self.assertEqual([data[k][2] for k in ("ends","back","gate")], counts)
            self.assertEqual(data["fb"], [0,0,0])
            self.assertEqual(data["why"], [0]*5)

    def test_mixed_leg_reasons_are_scoped_and_not_turns_for_normal_splits(self):
        rows = []
        for run, why in enumerate((1,10,2,9,99,3,4,8), 1):
            r = dict(run=run, at=500, phase=2, legs=[[1,1,0,600,1000,0,why],[2,2,0,1200,0,0,0]])
            rows.append(row(1250, "B", start=1200, roam=r))
        result = summary(analyse(rows))
        for name in ("ends","back","gate"):
            self.assertEqual(result[name], [1]*5)
        self.assertEqual(result["uncertain"], [0,0,0])

    def test_conflicting_windows_and_missing_leg_are_not_evidence(self):
        f = [1,1,0,600,1000,300,1]
        b = [2,2,0,1200,0,0,0]
        def window(*legs):
            return row(1250, "B", start=1200, roam=dict(run=1,at=500,phase=2,legs=list(legs)))
        for events in ([window(f,b),window(f[:-1]+[2],b)], [window(b)], [window(f,[3,*b[1:]])],
                       [window(f,b),window(f,[2,2,0,1220,0,0,0])]):
            result = summary(analyse(events))
            self.assertGreater(sum(result["uncertain"]),0)
            self.assertEqual(result["back"], [0]*5)
            self.assertEqual(result["gate"], [0]*5)
        closed = [2,2,0,1200,1300,0,5]
        final = dict(window(f,closed), mode="LOCK", ms=1310, active="STOP")
        self.assertEqual(summary(analyse([window(f,b),final]))["gate"], [1,0,0,0,0])

    def test_publish_reads_only_sealed_events_and_writes_only_aggregates(self):
        with TemporaryDirectory() as root:
            folder, out = Path(root)/"private", Path(root)/"out"
            folder.mkdir()
            events = folder/"events.jsonl"
            events.write_text("\n".join(map(json.dumps, [*stretch(), exit_row("link_timeout")])))
            (folder/"DONE").touch()
            reads = []
            def guard(op):
                def checked(path, mode="r", *args, **kw):
                    if "r" in mode:
                        reads.append(Path(path))
                    return op(path, mode, *args, **kw)
                return checked
            with patch("builtins.open", guard(builtins.open)), patch("io.open", guard(io.open)):
                publish(folder, out)
            self.assertEqual(reads, [events])
            data = json.loads((out/"pauses.json").read_text())
            self.assertEqual(data["ff"], [1,200,200])
            self.assertEqual(data["push"], [1,400,400])
            self.assertEqual(data["exits"], [1,1,0,0])
            self.assertTrue(all(type(n) is int for group in data.values() for n in group))
            self.assertFalse(any(s in str(data) for s in ("private","fixture","epoch","session","logged_ns")))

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
