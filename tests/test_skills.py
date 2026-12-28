"""高光技能的离线回归，使用最小时间线，不需要 Demo、歌曲、游戏和外部服务。"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1] / "skills"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT/path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def tool(skill, name):
    return load(name, "cs2-clip-"+skill+"/scripts/"+name+".py")


segment = tool("qc-export", "segment")
with mock.patch.dict(sys.modules, {"segment": segment}):
    moments = tool("qc-export", "moments")
locate = tool("select", "locate")
style = tool("edit", "structure")
compare = tool("edit", "compare")
select = tool("select", "shortlist")
HAS_CV2 = importlib.util.find_spec("cv2") is not None
HAS_AV = importlib.util.find_spec("av") is not None
angles = tool("record", "angles") if HAS_CV2 else None
grid = tool("beat", "grid")
draft = tool("edit", "draft")
recut = tool("edit", "recut")
mix = tool("mix", "remix")
qc = tool("qc-export", "inspect_cut") if (HAS_AV and HAS_CV2) else None
manager = load("manager", "manage.py")
SHA = "ab"*32


def event(frame, tick, src, player, other):
    return dict(frame=frame, tick=tick, time=frame/60, src=src, group=src.split("_")[0],
                player=player, other=other, beat=frame/30, track="track")


def project():
    return dict(
        title="高光", frames=180, takes="takes",
        chapters=[{"title": "开场", "frame": 0}, {"title": "双杀", "frame": 60}],
        sources={"first_pov": {"sha256": "cd"*32}, "next_pov": {"sha256": SHA},
                 "next_cam": {"sha256": SHA}},
        cuts=[
            dict(src="first_pov", keys=[[0, 0], [60, 64]]),
            dict(src="next_pov", keys=[[60, 150], [120, 210]], enter="white",
                 enter_len=6, accent=[[72, .6]], scope=[[156, 166]], grade="steel"),
            dict(src="next_cam", keys=[[120, 210], [180, 270]], sound="next_pov", exit="fade",
                 exit_len=8, lens=.3, focus=[100, 120], zoom=[1., 1.1])],
        events=[event(30, 32, "first_pov", "Bob", "A"),
                event(72, 162, "next_pov", "Amy", "B"),
                event(72, 162, "next_pov", "Amy", "C"),
                event(140, 230, "next_cam", "Amy", "D")],
        titles=[dict(at=.4, dur=.9), dict(at=1.5, dur=1.)])


class LocateAndExport(unittest.TestCase):
    def setUp(self):
        self.doc = project()

    def test_filter_keeps_global_position(self):
        found = locate.event_index(self.doc, player=" Amy ", chapter=2, same_tick=True)
        self.assertEqual(len(found), 1)
        self.assertEqual((found[0]["position"], found[0]["count"], found[0]["shot"]), (2, 2, 2))
        part = segment.interval(self.doc, event=found[0]["position"], before=1., after=1.)
        self.assertEqual((part["start"], part["stop"], part["kills"]), (60, 132, 2))
        self.assertEqual(part["events"], [dict(source_frame=72, frame=12, count=2)])
        self.assertEqual(part["event_window"]["actual_frames"], [12, 60])
        self.assertEqual(part["event_window"]["limited_by"], ["chapter_start"])

    def test_chapter_end(self):
        row = segment.interval(self.doc, event=3)
        self.assertEqual((row["stop"], row["kills"]), (180, 1))
        self.assertEqual(row["event_window"]["limited_by"], ["chapter_end"])

    def test_last_frame(self):
        self.doc["events"][-1]["frame"] = 179
        row = segment.interval(self.doc, event=3, before=0., after=.001)
        self.assertEqual((row["frames"], row["kills"]), (1, 1))

    def test_exclusive_stop(self):
        self.assertEqual(segment.interval(self.doc, frames=[30, 72])["kills"], 1)
        self.assertEqual(segment.interval(self.doc, frames=[72, 140])["kills"], 2)
        self.assertEqual(segment.interval(self.doc, chapter=2)["kills"], 3)

    def test_wrong_range(self):
        for args in [dict(chapter=0), dict(event=4), dict(event=2, before=-.1),
                     dict(event=2, after=float("nan")), dict(frames=[79, 79]), {},
                     dict(event=1, chapter=1), dict(frames=[0, 181])]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                segment.interval(self.doc, **args)

    def test_bad_chapter(self):
        self.doc["chapters"][1]["frame"] = 0
        for op in (locate.event_index, lambda d: segment.interval(d, chapter=2)):
            with self.assertRaises(ValueError):
                op(self.doc)

    def test_incompatible_movie(self):
        video = dict(codec_type="video", avg_frame_rate="30/1", nb_frames="180")
        with mock.patch.object(segment.subprocess, "check_output",
                               return_value=json.dumps({"streams": [video, {"codec_type": "audio"}]})):
            with self.assertRaisesRegex(ValueError, "60 fps"):
                segment.check(Path("short.mp4"), 180)

    def test_moments_skip_empty_and_keep_ids(self):
        self.doc["chapters"].append(dict(title="尾声", frame=160))
        book, files = moments.outline(self.doc)
        self.assertEqual(len(book["groups"]), 2)
        self.assertEqual(set(files), {"ch001", "ch002", "p001", "p002", "p003"})
        row = book["groups"][1]["points"][0]
        self.assertEqual((row["id"], row["position"], row["count"], row["kills"]), ("p002", 2, 2, 3))
        _, only = moments.outline(self.doc, chapter=2)
        self.assertEqual(set(only), {"ch002", "p002", "p003"})
        with self.assertRaises(ValueError):
            moments.outline(self.doc, chapter=3)

    def test_mismatch_same_frame(self):
        self.doc["events"][2]["tick"] += 1
        self.assertEqual(locate.event_index(self.doc, same_tick=True), [])
        with self.assertRaises(ValueError):
            moments.outline(self.doc)

    def test_sibling_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root/"cs2-clip-kit"/"outputs"/"卡点剪辑"/"一次剪辑"/"工程"/"剪辑表.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(self.doc), encoding="utf8")
            self.assertEqual(list(locate.find(root/"workspace")), [path.resolve()])
            self.assertEqual(locate.inspect(path)["source_count"], 3)
            self.assertEqual(len(locate.inspect(path)["missing_takes"]), 3)


class Selection(unittest.TestCase):
    def setUp(self):
        self.window = dict(round=18, start_tick=100, end_tick=1200, winner_side="T")
        self.primary = dict(round=18, tick=550, attacker_team_num=2, user_team_num=3, headshot=True,
                            attacker_steamid="11", user_steamid="22", user_name="A", seq=1, attacker_name="Amy")
        self.second = dict(self.primary, user_steamid="23", seq=2, headshot=False, user_name="B")

    def rows(self, *items):
        return [x for x, _ in select.grouped(SHA, "de_test", self.window, items, None)]

    def test_double_and_repeat(self):
        a = self.primary
        rows = self.rows(self.second, a, a, dict(a, tick=1201), dict(a, tick=99), dict(a, round=0),
                         dict(a, user_steamid="11"), dict(a, user_team_num=2), dict(a, attacker_steamid="0"))
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual([row["kills"], row["count_at_tick"], row["hs"]], [2, 2, 1])
        self.assertEqual(row["others"], ["A", "B"])
        self.assertTrue(row["won"])
        self.assertEqual((row["start_tick"], row["end_tick"]), (358, 678))

    def test_bot_victims(self):
        rows = self.rows(dict(self.primary, user_steamid="0"), dict(self.second, user_steamid=0))
        self.assertEqual(rows[0]["count_at_tick"], 2)

    def test_unknown_winner(self):
        del self.window["winner_side"]
        row = self.rows(self.primary, self.second)[0]
        self.assertIsNone(row["won"])
        opts = SimpleNamespace(min_kills=2, min_hs=1, same_tick=True, wins_only=True,
                               map="Test", player="amy", round=18, max_seconds=0)
        self.assertFalse(select.matches(row, opts))
        opts.wins_only = False
        self.assertTrue(select.matches(row, opts))

    def test_duplicate_conflict(self):
        with self.assertRaises(ValueError):
            self.rows(self.primary, dict(self.primary, headshot=False))

    def test_recording_plan_requires_verified_demo(self):
        row = self.rows(self.primary)[0]
        with self.assertRaises(ValueError):
            select.manifest([row], {})
        with tempfile.TemporaryDirectory() as tmp:
            demo = Path(tmp)/"test.dem"
            demo.write_bytes(b"checksum-test")
            with self.assertRaises(ValueError):
                select.manifest([row], {row["id"]: demo})
            row["demo_sha256"] = hashlib.sha256(demo.read_bytes()).hexdigest()
            chosen = select.manifest([row], {row["id"]: demo})[0]
            self.assertEqual(chosen["pov_names"], ["Amy"])

    def test_bad_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)/"core.json"
            p.write_text(json.dumps({"record": {"status": "ok", "output_sha256": SHA}, "data": {}}))
            with self.assertRaises(ValueError):
                select.catalogue([p])

    def test_identity(self):
        row = self.rows(self.primary)[0]
        meta = dict(demo_sha256=SHA, map_name="de_test", player_steamid="11", player_name="AMY")
        draft.validate_actor(row, meta)
        for change in [dict(map_name="de_alt"), dict(round=19), dict(player_name="Bob"),
                       dict(player_steamid="12"), dict(player_name=None)]:
            with self.assertRaises(ValueError):
                draft.validate_actor(row, dict(meta, **change))

class TimingAndEdit(unittest.TestCase):
    def setUp(self):
        self.doc = project()

    def test_same_tick_one_beat(self):
        g = grid.plan("120", "0", "3", [64, 64, 128], ["2", "4"])
        self.assertEqual((g["events"], g["positions"]), (3, 2))
        self.assertEqual(g["nodes"][0]["frame"], 60)
        self.assertAlmostEqual(g["nodes"][1]["average_speed"], 1.)
        frames, keys, nodes = draft.anchors({"ticks": [64, 64, 128]}, 0, 192, g)
        self.assertEqual((frames, keys, nodes[64]["count"]), (180, [[0, 0], [60, 64], [120, 128], [180, 192]], 2))

    def test_irregular_timing(self):
        grid1 = grid.plan("127", "-1/127", "10")
        self.assertTrue(all(abs(n["rounding_ms"]) <= 1000/120 for n in grid1["nodes"]))
        self.assertEqual(grid1["nodes"][0]["beat"], 1)
        self.assertLess(grid1["nodes"][-1]["frame"], 600)

    def test_invalid_grids(self):
        for ticks, beats in [([1, 1], ["1", "2"]), ([1, 2], ["1", "1.01"]),
                             ([2, 1], ["1", "2"]), ([3], ["6"]), (None, ["1"])]:
            with self.subTest(ticks=ticks), self.assertRaises(ValueError):
                grid.plan("120", "0", "3", ticks, beats)

    def test_draft_incompatible_grid(self):
        g = grid.plan("120", "0", "3", [63, 64], ["1", "2"])
        with self.assertRaises(ValueError):
            draft.anchors({"ticks": [64, 64]}, 0, 192, g)
        with self.assertRaises(ValueError):
            draft.anchors({"ticks": [64]}, 64, 192)
        with self.assertRaises(ValueError):
            draft.choose([{"id": "a"}, {"id": "b"}])
        self.assertEqual(draft.choose([{"id": "a"}, {"id": "b"}], "b")["id"], "b")

    def test_natural_speed(self):
        frames, keys, nodes = draft.anchors({"ticks": [64, 64]}, 0, 128)
        self.assertEqual(frames, 120)
        self.assertEqual(keys, [[0, 0], [60, 64], [120, 128]])
        self.assertIsNone(nodes[64]["beat"])
        for e in self.doc["events"]:
            e["beat"] = None
        result = grid.audit(self.doc)
        self.assertEqual(result["tracks"], {})
        self.assertEqual(result["unscored_events"], 4)

    def test_timeline_bpm(self):
        result = grid.audit(self.doc)
        self.assertEqual(result["positions"], 3)
        self.assertEqual(result["events"], 4)
        self.assertEqual(result["nodes"][1]["count"], 2)
        self.assertAlmostEqual(result["tracks"]["track"]["bpm"], 120.)
        self.assertAlmostEqual(result["max_rounding_ms"], 0.)
        with self.assertRaises(ValueError):
            grid.fit([dict(beat=1, time=0), dict(beat=1, time=1)])
        self.assertIsNone(grid.fit([dict(beat=1, time=0)])["bpm"])

    def test_same_tick_split(self):
        self.doc["events"][2].update(frame=73, time=73/60)
        with self.assertRaises(ValueError):
            grid.audit(self.doc)

    def test_split_preserves_source_times(self):
        original = deepcopy(self.doc)
        out, track = recut.split(self.doc, chapter=2, plain_edges=True)
        self.assertEqual(original, self.doc)
        self.assertEqual(track["shot_numbers"], [2, 3])
        self.assertEqual((out["frames"], out["chapters"][0]["frame"]), (120, 0))
        self.assertEqual(out["cuts"][0]["keys"], [[0, 150], [60, 210]])
        self.assertEqual(out["cuts"][0]["accent"], [[12, .6]])
        self.assertNotIn("enter", out["cuts"][0])
        self.assertNotIn("exit_len", out["cuts"][1])
        self.assertAlmostEqual(out["events"][0]["time"], .2)
        self.assertAlmostEqual(out["titles"][0]["at"], -.6)
        self.assertEqual(out["titles"][1]["at"], .5)
        self.assertEqual([e["tick"] for e in out["events"]], [162, 162, 230])
        self.assertEqual(grid.audit(out)["positions"], 2)

    def test_replace_one_and_forget_camera_effects(self):
        out, _ = recut.split(self.doc, shots=[3, 3], swaps={3: "next_pov"}, grades={3: "shade"})
        c = out["cuts"][0]
        self.assertEqual((c["grade"], c["scope"]), ("shade", [[156, 166]]))
        self.assertTrue({"focus", "lens", "zoom", "sound"}.isdisjoint(c))
        self.assertEqual(out["events"][0]["src"], "next_pov")
        self.assertEqual(out["events"][0]["frame"], 20)
        self.assertEqual(out["chapters"][0]["frame"], 0)
        self.assertEqual(out["frames"], 60)

    def test_bad_replacement(self):
        with self.assertRaises(ValueError):
            recut.split(self.doc, shots=[3, 3], swaps={3: "first_pov"})
        with self.assertRaises(ValueError):
            recut.split(self.doc, chapter=1, swaps={3: "next_pov"})
        with self.assertRaises(ValueError):
            recut.pairs(["2=a", "2=b"])
        self.doc["chapters"][1]["frame"] = 65
        with self.assertRaises(ValueError):
            recut.split(self.doc, chapter=2)

    def test_first_person_identity(self):
        check = lambda meta: recut.verify_actor(self.doc, 3, "next_pov", meta)
        self.assertEqual(check(dict(player_name=" AMY ")), "原录")
        self.assertEqual(check({}), "原片同机位事件")
        for plan in [dict(pov_names=["amy", "bob"]), dict(player_name="BoB")]:
            with self.assertRaises(ValueError):
                check(plan)
        self.doc["events"][1]["player"] = "Bob"
        with self.assertRaises(ValueError):
            check({})

    @unittest.skipUnless(HAS_CV2, "需要安装 opencv-python (cv2)")
    def test_angle_generation(self):
        shot = SimpleNamespace(start=3, stop=7, duration=4)
        points = angles.sample_points(shot, 10, None)
        self.assertEqual(points, [3, 4, 5, 6])
        self.assertEqual(angles.sample_points(shot, 1, [6, 3]), [3, 6])
        for frames in ([3, 7], [4, 4], []):
            with self.assertRaises(ValueError):
                angles.sample_points(shot, 1, frames)

    @unittest.skipUnless(HAS_CV2, "需要安装 opencv-python (cv2)")
    def test_different_camera_clock(self):
        ticks = np.array([100., 101., 102.])
        cam = SimpleNamespace(name="cam", fps=120, count=5, seconds=lambda t: (t-100)/64)
        out = angles.times_at(cam, ticks)
        self.assertEqual([r["source_frame"] for r in out], [0, 2, 4])
        with self.assertRaises(ValueError):
            angles.times_at(cam, ticks-1)

    @unittest.skipUnless(HAS_AV and HAS_CV2, "需要安装 PyAV 与 OpenCV")
    def test_contact_boundaries(self):
        edit = SimpleNamespace(data=self.doc, events=self.doc["events"], cuts=[])
        rows = qc.positions(edit, "details", 2, {"video": {"bright": [], "dark": [[59, 62]], "freeze": []}})
        self.assertTrue(all(60 <= r["frame"] < 180 for r in rows))
        self.assertEqual(len(rows), len({r["frame"] for r in rows}))
        self.assertIn("event x2", next(r["reason"] for r in rows if r["frame"] == 72))
        self.assertTrue(any("dark" in r["reason"] for r in rows))

class StyleMusicAndFiles(unittest.TestCase):
    def test_timing_distribution(self):
        doc = project()
        result = style.exact(doc)
        self.assertEqual(result["shots"]["count"], 3)
        self.assertEqual(result["by_type"], {"pov": 2, "cam": 1})
        self.assertEqual(result["frames_by_type"], {"pov": 120, "cam": 60})
        self.assertEqual(result["beat_events"], 4)
        doc["cuts"][-1]["keys"][-1][0] = 175
        with self.assertRaises(ValueError):
            style.exact(doc)

    def test_boundary_tolerance_and_false_positives(self):
        truth = style.exact(project())
        data = dict(method="candidates", start=0., stop=3.,
                    boundaries=[dict(time=f/60) for f in [10, 58, 61, 123]])
        r = compare.compare(truth, data)
        self.assertEqual(r["counts"]["matches"], 1)
        self.assertEqual(r["missed_frames"], [120])
        self.assertEqual(r["extra_frames"], [10, 61, 123])
        part = compare.compare(truth, dict(data, start=1., boundaries=[]))
        self.assertEqual(part["missed_frames"], [120])
        self.assertIsNone(part["counts"]["precision"])
        with self.assertRaises(ValueError):
            compare.compare(truth, dict(data, stop=5.))

    def test_fade_and_hard_cut(self):
        measures = []
        for f in range(60):
            level = 245 if 37 <= f < 42 else 75
            signal = .95 if f in (12, 37, 42) else .03
            measures.append([f/60, signal, signal, signal, level])
        peaks = style.adaptive_peaks(measures, .085, .4)
        self.assertEqual([x["kind"] for x in peaks], ["change", "fade"])
        self.assertAlmostEqual(peaks[0]["time"], .2)
        self.assertAlmostEqual(peaks[1]["time"], 39/60)

    def test_onset_rank_from_timecodes(self):
        listen = tool("beat", "listen")
        t = .3+np.arange(12)*60/127
        candidates = listen.rank(t, np.ones(12))
        self.assertAlmostEqual(candidates[0]["bpm"], 127.)
        self.assertEqual(candidates[0]["hits_within_45ms"], 12)
        with self.assertRaises(ValueError):
            listen.rank(t, np.ones(12), 180, 130)

    def test_samples(self):
        self.assertEqual(mix.region(project(), chapter=2), (48000, 144000))
        self.assertEqual(mix.region(project(), frames=[1, 2]), (800, 1600))
        for frames in ([0, 181], [6, 6], [2.5, 3]):
            with self.assertRaises(ValueError):
                mix.region(project(), frames=frames)

    def test_no_change_outside(self):
        a = np.full((4000, 2), .125, dtype="f")
        b = a.copy()
        before = a+b
        out = mix.level(np.add, a, b, before, 0, (800, 3200), -6, 0, 2)
        np.testing.assert_array_equal(before[:801], out[:801])
        np.testing.assert_array_equal(before[3199:], out[3199:])
        self.assertLess(out[2000, 0], before[2000, 0])
        np.testing.assert_array_equal(b, .125)

    def test_guard_stems_and_game_only(self):
        a = np.full((800, 2), .125, dtype="f")
        b = a.copy()
        with self.assertRaises(ValueError):
            mix.level(np.add, a, b, a, 0, (0, 800), 0, 0, 4)
        with self.assertRaises(ValueError):
            mix.level(np.add, a, b, a+b, 0, (0, 700), 0, 0, 4, game_only=True)
        with self.assertRaises(ValueError):
            mix.level(np.add, a, b, a+b, 0, (0, 800), -6, 0, 4, game_only=True)
        out = mix.level(np.add, a, b, a+b, 0, (0, 800), 0, 0, 4, game_only=True)
        np.testing.assert_array_equal(a, 0.)
        np.testing.assert_array_equal(out, b)

    def test_install_and_idempotency(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            plan = manager.plan(dest)
            self.assertEqual(len(plan), 6)
            self.assertTrue(all(row[-1] == "新增" for row in plan))
            manager.install(plan)
            manager.install(manager.plan(dest))
            self.assertTrue(all(row[-1] == "相同" for row in manager.plan(dest)))
            self.assertTrue((dest/"cs2-clip-qc-export"/"assets"/"moments.html").is_file())

    def test_no_partial_writes_on_conflict_and_force_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            clash = dest/"cs2-clip-mix"
            clash.mkdir()
            file = clash/"SKILL.md"
            file.write_bytes(b"old")
            with self.assertRaises(FileExistsError):
                manager.install(manager.plan(dest))
            self.assertEqual(list(dest.iterdir()), [clash])
            self.assertEqual(file.read_bytes(), b"old")
            manager.install(manager.plan(dest), force=True)
            self.assertTrue(all(row[-1] == "相同" for row in manager.plan(dest)))

    def test_all_skills_metadata_and_doctor(self):
        for key in manager.IDS:
            skill = manager.PREFIX + key
            ui = (ROOT/skill/"agents/openai.yaml").read_text(encoding="utf8")
            self.assertIn("$"+skill, ui)
        info = manager.doctor()
        self.assertEqual(len(info["skills_valid"]), 6)
        self.assertIn("core_modules", info)
        self.assertIn("recording", info)
        self.assertEqual(set(manager.AGENT_TARGETS), {"claude", "codex", "antigravity", "agents"})


class PortableExportTests(unittest.TestCase):
    @unittest.skipUnless(HAS_AV and HAS_CV2, "需要安装 PyAV 与 OpenCV")
    def test_poster_exposure(self):
        posters = tool("qc-export", "posters")
        white = np.full((36, 64, 3), 250, dtype=np.uint8)
        dark = np.zeros_like(white)
        grey = np.full_like(white, 107)
        self.assertGreater(posters.measure(grey, 0), posters.measure(white, 0))
        self.assertGreater(posters.measure(grey, 0), posters.measure(dark, 0))

    def test_moment_page_preserves_original(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            (out/"moments.json").write_text('{"groups":[],"files":{},"title":"</script>"}')
            with mock.patch.object(moments, "validate"):
                with mock.patch("builtins.print"):
                    moments.page(out)
                with self.assertRaises(FileExistsError):
                    moments.page(out)
                with self.assertRaises(ValueError):
                    moments.page(out, "../escape.html")
            html = (out/"index.html").read_text(encoding="utf8")
            self.assertNotIn('"title":"</script>"', html)
            self.assertIn('window.receiveClip', html)

    def test_invalid_media_and_duplicate_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            book, _ = moments.outline(project())
            book["files"] = {}
            with self.assertRaisesRegex(ValueError, "清单不完整"):
                moments.validate(out, book)
            book["groups"][0]["points"][0]["id"] = "../fake"
            with self.assertRaisesRegex(ValueError, "编号"):
                moments.validate(out, book)

    def test_independent_install_subset(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            manager.install(manager.plan(folder, ["qc-export", "qc-export", "select"]))
            self.assertEqual(len(list(folder.iterdir())), 2)
            self.assertTrue((folder/"cs2-clip-select"/"scripts"/"shortlist.py").is_file())
            self.assertTrue((folder/"cs2-clip-qc-export"/"scripts"/"segment.py").is_file())
            with self.assertRaises(ValueError):
                manager.plan(folder, ["unknown"])


if __name__ == "__main__":
    unittest.main()
