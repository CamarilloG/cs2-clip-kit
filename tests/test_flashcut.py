from pathlib import Path
import random
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1] / "src" / "edit" / "flashcut"
sys.path.insert(0, str(ROOT))
import catalog
import generate
import planner

STYLES = catalog.read(ROOT / "styles.json")


def fixture(*ticks):
    events = [dict(id=str(i), tick=t, hs=False, other="p" + str(i), pos=[100, 0, 0])
              for i, t in enumerate(ticks)]
    return dict(player="p", side=2, round=7, map="de_nuke", events=events,
                pov="pov", root="takes", offset=0, cameras={}, sha256="a"*64, lo=1, hi=8000)


def cut(c, key="pulse", available=36):
    song = dict(bpm=127 if key == "pulse" else 128, cue=0, file="track.flac",
                sha256="b"*64, available=available)
    return planner.arrange(c, STYLES[key], song)


def camera(c):
    points = [[t, 0, 0, 36, 100, 0, 36, 75, 0] for t in (1, 2000)]
    c["cameras"]["cam"] = dict(lo=1, hi=2000, sha256=c["sha256"], offset=0,
                               depth=True, shots=[points])
    return c


class TestPlanner(unittest.TestCase):
    def test_same_tick_distinct_events(self):
        c = fixture(400, 400)
        c["events"].append(c["events"][0])
        doc, proof = cut(c)
        self.assertEqual((proof["events"], proof["positions"]), (2, 1))
        self.assertEqual(len({e["frame"] for e in doc["events"]}), 1)
        self.assertEqual(len(doc["cuts"][0]["accent"]), 1)

    def test_invalid_events(self):
        conflict = fixture(400, 500)
        conflict["events"][1]["id"] = "0"
        for c in (conflict, fixture(), fixture(1), fixture(8000), fixture(7), fixture(7993),
                  fixture(400.2), fixture(*range(500, 506)), dict(fixture(300), side=0)):
            with self.assertRaises(ValueError):
                cut(c)

    def test_stable_order(self):
        c = fixture(800, 400, 400, 450)
        a = cut(c)
        c["events"].reverse()
        self.assertEqual(a, cut(c))

    def test_adjacent_frames(self):
        doc, _ = cut(fixture(400, 401, 402))
        a, b, c = doc["events"]
        self.assertEqual([b["frame"], c["frame"]], [a["frame"] + 1, a["frame"] + 2])
        self.assertIsNone(b["beat"])

    def test_jump(self):
        doc, proof = cut(fixture(400, 425, 4300))
        self.assertEqual(len(doc["cuts"]), 2)
        self.assertGreater(proof["sections"][-1]["skipped_ticks"], 3600)
        self.assertEqual(len(doc["music"]), 1)

    def test_suitable_angles(self):
        c = camera(fixture(400, 500))
        self.assertEqual(len(cut(c)[0]["cuts"]), 1)
        doc, _ = cut(c, "cinema")
        self.assertEqual([x["src"] for x in doc["cuts"]], ["cam", "pov", "cam"])
        self.assertTrue(all(x.get("sound", x["src"]) == "pov" for x in doc["cuts"]))
        self.assertTrue(all(x["src"] == "pov" for x in doc["events"]))
        c["events"][-1]["pos"] = [-100, 0, 0]
        self.assertIsNone(cut(c, "cinema")[1]["sections"][0]["outro"])

    def test_wrong_camera(self):
        for patch in (dict(sha256="d"*64), dict(lo=600), dict(hi=100)):
            c = camera(fixture(400))
            c["cameras"]["cam"].update(patch)
            self.assertEqual(len(cut(c, "cinema")[0]["cuts"]), 1)

    def test_short_track(self):
        with self.assertRaises(ValueError):
            cut(fixture(400), available=1)

    def test_timing(self):
        rng = random.Random(501)
        for _ in range(500):
            ticks = [300]
            for i in range(rng.randrange(5)):
                ticks.append(ticks[-1] + rng.choice([0, 1, 5, 7, 8, 64, 128, 129, 218, rng.randint(2, 650)]))
            for key in STYLES:
                doc, proof = cut(fixture(*ticks), key)
                events = doc["events"]
                self.assertEqual([e["tick"] for e in events], ticks)
                self.assertLessEqual(proof["max_rounding_ms"], 8.3334)
                self.assertEqual(doc["cuts"][0]["keys"][0][0], 0)
                self.assertEqual(doc["cuts"][-1]["keys"][-1][0], doc["frames"])
                for a, b in zip(doc["cuts"], doc["cuts"][1:]):
                    self.assertEqual(a["keys"][-1][0], b["keys"][0][0])
                for e in events:
                    self.assertLessEqual(abs(e["frame"]/60 - e["time"]), 1/120 + 1e-9)
                last = next(e for e in reversed(events) if e["beat"] is not None)
                bars = (proof["music_start"] + last["time"]) * proof["bpm"] / 240
                self.assertAlmostEqual(bars, round(bars))


class TestWorker(unittest.TestCase):
    def test_job(self):
        book = dict(clips={"a": 1}, tracks={"phantom": 2})
        job = dict(clip_id="a", style="pulse")
        self.assertEqual(generate.request(job, book, STYLES), (1, STYLES["pulse"], 2))
        for bad in (dict(job, prompt="x"), dict(job, path="file"), dict(job, style="other"),
                    dict(job, clip_id="../a"), dict(job, clip_id=None), {}, []):
            with self.assertRaises(ValueError):
                generate.request(bad, book, STYLES)

    def test_invalid_recording(self):
        with self.assertRaisesRegex(ValueError, "MP4"):
            catalog.material(dict(movie=__file__, movie_sha256="0"*64))

    def test_publish_and_cache(self):
        def fake_encode(clip, doc, proof, raw, folder):
            movie = folder / "highlight.mp4"
            movie.write_bytes(b"mock")
            catalog.write(folder / "result.json", dict(proof, passed=True, sha256=catalog.sha(movie)))

        job = dict(clip_id="demo", style="pulse")
        plan = ({}, {}, dict(fingerprint="1"*64, camera_shots=0), [])
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(generate, "prepare", return_value=plan):
            with mock.patch.object(generate, "encode", side_effect=RuntimeError):
                with self.assertRaises(RuntimeError):
                    generate.run(job, {}, tmp)
                self.assertFalse(any(p.is_dir() for p in Path(tmp).iterdir()))
            with mock.patch.object(generate, "encode", side_effect=fake_encode) as encode:
                first = generate.run(job, {}, tmp)
                self.assertFalse(first["cache_hit"])
                self.assertTrue(generate.run(job, {}, tmp)["cache_hit"])
                self.assertEqual(encode.call_count, 1)
                path = Path(first["movie"])
                path.write_bytes(b"bad")
                with self.assertRaises(RuntimeError):
                    generate.run(job, {}, tmp)
                self.assertEqual(path.read_bytes(), b"bad")


if __name__ == "__main__":
    unittest.main()
