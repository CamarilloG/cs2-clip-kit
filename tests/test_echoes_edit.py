"""用临时数据检查剪辑引擎，无需安装游戏或加载实际比赛。"""
from __future__ import annotations

import json
from pathlib import Path
from shutil import which
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"src"/"edit"))
from echoes import align, capture, collect, preflight, review, sound, timeline
from echoes.timeline import Cut, Edit, SR, Source, time_curve

try:
    from echoes import look, render, verify
except ModuleNotFoundError as error:
    if error.name not in {"av", "cv2", "PIL"}:
        raise
    look = render = verify = None


class TimingTests(unittest.TestCase):
    def test_keyframes_and_inverse(self):
        c = Cut(dict(src="x", keys=[[24, 234], [77, 277], [120, 321]]))
        self.assertAlmostEqual(c.at(277), 77)
        self.assertEqual(c.duration, 96)
        self.assertGreaterEqual(c.speed.min(), 0)
        self.assertEqual(c.frames[-1], 119)
        self.assertAlmostEqual(c.curve(77), 277.)
        with self.assertRaises(ValueError):
            c.at(344.)

    def test_disallow_reverse_and_fractional_frame(self):
        for keys in ([[0, 3], [0, 4]], [[-1, 3], [20.1, 4]], [[0, 3], [20, 2]],
                     [[0, 3, 5], [60, 67, 5]], [[0, 3], [10, np.nan]]):
            with self.subTest(keys=keys), self.assertRaises(ValueError):
                time_curve(keys)

    def test_three_columns_mean_speed(self):
        curve = time_curve([[0, 0, 1], [60, 64, 1]])
        self.assertAlmostEqual(curve(30), 32)
        self.assertAlmostEqual(curve.derivative()(15), 64/60)

    def test_disallow_crossing_a_camera_cut(self):
        s = Source("x", Path("v"), None, Path("a"), 120., 240,
                   dict(start_tick=12, cameras=[[[12]], [[44]]]), 0.)
        Cut(dict(src="x", keys=[[0, 13], [30, 44]])).check(s)
        with self.assertRaisesRegex(ValueError, "跨越"):
            Cut(dict(src="x", keys=[[0, 33], [30, 70]])).check(s)
        with self.assertRaisesRegex(ValueError, "越界"):
            Cut(dict(src="x", keys=[[0, 70], [120, 143]])).check(s)

    def test_dissolve_must_fit(self):
        for match in ([8, 4], [1.2, 0], [-1, 10], [0]):
            with self.subTest(match=match), self.assertRaises(ValueError):
                Cut(dict(src="x", sound="y", keys=[[20, 1], [30, 9]], match=match))

    def test_cannot_match_unrelated_replays(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"edit.json"
            base = dict(frames=40, sources={"a": {}, "b": {}}, events=[], takes="takes",
                        cuts=[dict(src="a", sound="b", keys=[[0, 2], [40, 40]])])
            path.write_text(json.dumps(base))
            def fake(f, _):
                return Source(f.name, Path("v"), None, Path("w"), 120, 120,
                              dict(start_tick=0, demo_sha256=f.name), 0)
            with patch.object(Source, "load", side_effect=fake), self.assertRaisesRegex(ValueError, "不同回放"):
                Edit(path)

    def test_two_people_can_share_a_frame(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"a.json"
            base = dict(frames=120, cuts=[dict(src="a", keys=[[0, 1000], [120, 1128]])],
                        events=[dict(src="a", tick=1064, frame=60, time=1, other=name) for name in "AB"])
            path.write_text(json.dumps(base))
            self.assertEqual(len(Edit(path, False).events), 2)
            base["events"][0]["tick"] += 1
            path.write_text(json.dumps(base))
            with self.assertRaisesRegex(ValueError, "落点"):
                Edit(path, False)
            base["events"] = []
            base["cuts"][0]["keys"][0][0] = 1
            path.write_text(json.dumps(base))
            with self.assertRaisesRegex(ValueError, "断裂"):
                Edit(path, False)


class ExportTests(unittest.TestCase):
    def test_review_counts_tied_events_only_once_per_button(self):
        from types import SimpleNamespace
        d = dict(chapters=[dict(frame=0, title="开场"), dict(frame=40, title="A · 乙")])
        e = SimpleNamespace(frames=80, data=d, events=[{"frame": f} for f in [50, 39, 40, 50]])
        sections = review.sections(e)
        self.assertEqual(sections[0]["hits"], [(39, 1)])
        self.assertEqual(sections[1]["hits"], [(40, 1), (50, 2)])
        d["chapters"][0]["frame"] = 3
        with self.assertRaises(ValueError):
            review.sections(e)

    def test_review_escapes_chapter_titles_and_local_paths(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path, movie = root/"回看.html", root/"影 片#1.mp4"
            movie.touch()
            text = "</script><x>知名选手"
            data = dict(title=text, chapters=[dict(frame=0, title=text)])
            e = SimpleNamespace(frames=80, data=data, events=[])
            review.make(e, movie, path)
            page = path.read_text(encoding="utf8")
            self.assertNotIn(text, page)
            self.assertIn("%231.mp4", page)
            self.assertNotIn("__EDL__", page)
            self.assertNotIn(str(root), page)
            with self.assertRaises(FileExistsError):
                review.make(e, movie, path)

    def test_collect_checks_copies_before_reuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dest = Path(tmp)/"a", Path(tmp)/"b"
            src.write_bytes(b"original")
            self.assertEqual(collect.copy_file(src, dest), collect.digest(src))
            src.write_bytes(b"changed")
            with self.assertRaises(FileExistsError):
                collect.copy_file(src, dest)
            self.assertEqual(dest.read_bytes(), b"original")

    def test_collect_only_uses_child_directories(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)/"collect"
            e = SimpleNamespace(data={}, cuts=[SimpleNamespace(src="../bad", data={})])
            with self.assertRaises(ValueError):
                collect.collect(e, folder)
            self.assertFalse(folder.exists())


class CameraTests(unittest.TestCase):
    def setUp(self):
        self.keys = [[11, 0, 0, 0, 30, 0, 0, 50, 3], [13, 10, 0, 0, 33, 0, 0, 46, 0]]
        self.plan = dict(start_tick=11, end_tick=13, fps=120, cameras=[self.keys])

    def test_curve_and_check(self):
        x = capture.trajectory(self.keys, 11, 13)
        self.assertEqual(x[0], self.keys[0][1:])
        self.assertEqual(x[-1], self.keys[-1][1:])
        self.assertAlmostEqual(x[1][0], 5.)
        self.keys[0][7] = 3
        with self.assertRaises(ValueError):
            capture.trajectory(self.keys, 11, 13)

    def test_track_and_player_are_exclusive(self):
        js = capture.build_js(self.plan, Path("camera"))
        self.assertIn("echoes_cut 0", js)
        self.assertNotIn("/*COMMANDS*/", js)
        self.assertIn("add depth", js)
        self.plan["pov_names"] = ["A", "B"]
        with self.assertRaises(ValueError):
            capture.build_js(self.plan, Path("pov"))
        del self.plan["cameras"]
        js = capture.build_js(self.plan, Path("pov"), False)
        self.assertIn('["A", "B"]', js)
        self.assertNotIn("add depth", js)

    def test_existing_output_is_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            capture.record(dict(self.plan, demo="demo.dem", id="test"), root, root, True)
            js = (root/"test"/"preview.js").read_text()
            with self.assertRaises(FileExistsError):
                capture.record(dict(self.plan, demo="demo.dem", id="test"), root, root, True)
            self.assertEqual((root/"test"/"preview.js").read_text(), js)

    def test_preflight(self):
        tri = np.array([[[16., -2., -2], [16., 3., -2], [16., 0, 8.]]])
        view = preflight.SightLines(tri)
        self.assertTrue(view.blocked(np.zeros(3), np.array([21., 0, 0])))
        self.assertFalse(view.blocked(np.zeros(3), np.array([0., 21., 0])))
        self.assertFalse(view.blocked(np.zeros(3), np.array([14., 0., 0.])))
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)/"map.tri"
            tri.astype("<f4").tofile(dest)
            geo = preflight.Triangles(dest)
            before, r = preflight.solve(geo, self.keys, False)
            self.assertTrue(r["blocked"])
            after, r = preflight.solve(geo, self.keys, True)
            del geo  # Windows 映射文件释放后才能清理临时目录。
            self.assertFalse(r["blocked"])
            np.testing.assert_allclose(np.array(after)[:, 4:7], np.array(before)[:, 4:7])


class AudioTests(unittest.TestCase):
    def test_camera_changes_do_not_fade_a_continuous_recording(self):
        a = Cut(dict(src="pov", keys=[[0, 1], [20, 32]]))
        b = Cut(dict(src="cam", sound="pov", keys=[[20, 32], [40, 71]]))
        c = Cut(dict(src="pov", keys=[[40, 99], [50, 110]]))
        d = Cut(dict(src="pov", mute=True, keys=[[50, 110], [60, 130]]))
        e = Cut(dict(src="pov", keys=[[60, 130], [70, 140]]))
        self.assertEqual(list(sound.audio_spans([a, b, c, d, e])), [[a, b], [c], [e]])

    def test_alignment(self):
        x = np.zeros((SR, 2), np.float32)
        for i in (200, 360, 790):
            p = 48*(i-33)
            x[p:p+400] = .67
        r = align.fit(x, [.2, .36, .79], -.039)
        self.assertEqual(r["matched"], 3)
        self.assertAlmostEqual(r["offset"], -.033, delta=.004)
        silent = align.fit(x*0, [.2, .36, .79], -.019)
        self.assertEqual(silent["offset"], -.019)
        self.assertEqual(silent["matched"], 0)

    def test_only_one_onset_keeps_the_recording_offset(self):
        x = np.zeros((SR, 2), np.float32)
        x[7900:8060] = .8
        fit = align.fit(x, [.18], -.033)
        self.assertEqual(fit["matched"], 1)
        self.assertEqual(fit["offset"], -.033)

    def test_unchanged_speed_preserves_stereo(self):
        x = np.random.default_rng(1).normal(size=(SR, 2)).astype(np.float32)
        y = sound.retime(x, np.arange(SR-20)+10, [54, 560])
        np.testing.assert_array_equal(y, x[10:-10])

    def test_transient_locations_after_slow_and_fast_playback(self):
        x = np.zeros((SR, 2), np.float32)
        p = np.array([8500, 35000])
        x[p, 0] = 1
        for rate in (.5, 1.8):
            clock = np.arange(0, SR-2, rate)
            y = sound.retime(x, clock, p)
            peaks = np.where(y[:, 0]>.95)[0]
            np.testing.assert_allclose(peaks, p/rate, atol=1.)
            self.assertEqual(float(y[:, 1].max()), 0)

    def test_ceiling(self):
        x = np.zeros((SR, 2), np.float32)
        x[1012] = 2
        y = sound.master(x, x)
        self.assertLessEqual(float(abs(y).max()), .842)
        self.assertEqual(np.argmax(y[:, 0]), 1012)

    @unittest.skipUnless(verify, "需要剪辑依赖")
    def test_delay(self):
        x = np.zeros((SR, 2), np.float32)
        x[1012] = 2
        self.assertEqual(verify.correlation(x[:, 0], np.roll(x[:, 0], 8))[0], 8)

    def test_wrong_music_fingerprint_fails_before_decode(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)/"track.wav"
            p.write_bytes(b"a")
            with self.assertRaisesRegex(ValueError, "配乐版本"):
                sound.score(dict(music=[dict(file=p.name, sha256="b")], frames=60), p.parent)


@unittest.skipUnless(render, "需要剪辑依赖")
class PictureTests(unittest.TestCase):
    @unittest.skipUnless(look and (look.FONTS/"msyhbd.ttc").exists(), "需要中文字幕字体")
    def test_long_chinese_and_latin_names(self):
        for line in ["游戏名 ABC 全段保留", "    玩家    乙 ", "★ 昵称 🐾", "过长名称"*36]:
            rgb, mask = look.notice(line, "PLAYER", True, 2, 1920)
            self.assertEqual(rgb.shape[:2], mask.shape)
            self.assertEqual(rgb.shape[0], 32)
            self.assertLess(rgb.shape[1], 630)
            self.assertTrue(np.any(mask))

    def test_scope_and_grade(self):
        full = np.full((360, 640, 3), 140, np.uint8)
        img = look.crop(full, 1., 0., 0., 0., (640, 282))
        graded = look.grade(img, "base", 0., .27, .17)
        self.assertEqual(img.shape, graded.shape)
        self.assertGreater(graded[140, 300, 2], graded[140, 300, 0])
        scoped = look.reticle(graded, True)
        self.assertEqual(int(scoped[0, 0, 0]), 0)
        self.assertGreater(int(scoped[131, 316, 1]), 70)

    def test_film_frame_sizes_and_title(self):
        c = Cut(dict(src="x_cam", keys=[[0, 1], [60, 65]], backlight=[20, 120], lens=.75))
        titles = [dict(at=0., dur=1., lines=[["AFTERIMAGE", .52, 0]])]
        for w in (640, 960, 1280, 1920):
            frame = np.zeros((w*9//16, w, 3), np.uint8)
            z = np.full(frame.shape[:2], 16, np.uint8)
            result = render.film_frame(frame, z, c, 30, [], titles, w)
            self.assertEqual(result.shape, frame.shape)
            self.assertEqual(int(result[0].max()), 0)
            self.assertGreater(int(result.max()), 210)

    def test_zero_exposure_is_one_unmodified_sample(self):
        reader = render.Reader.__new__(render.Reader)
        frames = np.stack([np.zeros((12, 8, 3), "u1"), np.full((12, 8, 3), 250, "u1")])
        reader.get = frames.__getitem__
        out = reader.exposure(.51, 0., (0, 1))
        np.testing.assert_array_equal(out, frames[1])
        out[:] = 0
        self.assertEqual(frames[1, 0, 0, 0], 250)
        self.assertEqual(int(reader.exposure(.5, 1., (0, 1))[0, 0, 0]), 125)
        self.assertEqual(int(reader.exposure(.6, 0., (0, 0))[0, 0, 0]), 0)

    def test_run_detection(self):
        self.assertEqual(verify.spans([1, 1, 0, 1, 0, 1, 1], 2), [[0, 2], [5, 7]])

    def test_chapters(self):
        data = dict(frames=80, chapters=[dict(frame=0,title="第一段"), dict(frame=35,title="A=B")])
        tags = render.chapters(data)
        self.assertIn("TIMEBASE=1/60\nSTART=35\nEND=80\ntitle=A\\=B", tags)
        data["chapters"][1]["frame"] = 80
        with self.assertRaises(ValueError):
            render.chapters(data)

    @unittest.skipUnless(which("ffmpeg") and which("ffprobe"), "需要 FFmpeg")
    def test_mux_preserves_fractional_lengths(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for n in (17, 22, 41):
                p = Path(tmp)/f"shot-{n}.mp4"
                import subprocess
                frame = np.zeros((360, 640, 3), np.uint8)
                subprocess.run(render.encoder(640, p, 23), input=frame.tobytes()*n, check=True)
                paths.append(p)
            combined = Path(tmp)/"film.mp4"
            data = dict(frames=80, chapters=[dict(frame=0,title="第一段"), dict(frame=32,title="A=B")])
            render.mux(paths, None, combined, data)
            v = timeline.probe(combined)["video"]
            self.assertEqual(int(v["nb_frames"]), 80)
            self.assertEqual(v["avg_frame_rate"], "60/1")
            for key in ("color_space", "color_primaries", "color_transfer"):
                self.assertEqual(v[key], "bt709")
            from types import SimpleNamespace
            edit = SimpleNamespace(frames=80, data=data)
            stats = verify.chapter_stats(combined, edit)
            self.assertLess(stats["max_time_error_ms"], .01)
            self.assertEqual(stats["count"], 2)
            with self.assertRaisesRegex(ValueError, "章节标题"):
                data["chapters"][1]["title"] = "标题不符"
                verify.chapter_stats(combined, edit)
            result = subprocess.check_output(["ffprobe", "-v", "error", "-of", "json",
                                              "-show_chapters", str(combined)])
            ch = json.loads(result)["chapters"]
            self.assertEqual(ch[0]["tags"]["title"], "第一段")
            self.assertEqual(ch[1]["tags"]["title"], "A=B")
            self.assertAlmostEqual(float(ch[1]["start_time"]), 32/60, delta=.001)
            with self.assertRaises(FileExistsError):
                render.mux(paths, None, combined)


if __name__ == "__main__":
    unittest.main()
