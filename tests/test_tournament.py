"""赛事回放剪辑的输入、现场声和画面验收。测试不启动客户端，不要求真实比赛或原曲。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import sys
import unittest

import importlib.util
import numpy as np

HAS_AV = importlib.util.find_spec("av") is not None
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"src"/"edit"/"tournament"))
import assembly
import venue
checks = None
if HAS_AV:
    import checks
sys.path.pop(0)


@unittest.skipUnless(HAS_AV, "需要安装 PyAV (av)")
class TestTournament(unittest.TestCase):
    def test_pts_offset_keeps_display_clock(self):
        with TemporaryDirectory() as base:
            root = Path(base)
            path = root/"video.mp4"
            path.write_bytes(b"record")
            item = {"video":path.name,"sha256":assembly.digest(path)}
            vid = dict(avg_frame_rate="60000/1001",width=1920,height=1080,duration="1.0",
                       start_time="0.016683",nb_frames="60")
            audio = dict(duration="1.01",start_time="0.0")
            api = SimpleNamespace(probe=lambda _:dict(video=vid,audio=audio), Source=lambda *a:a)
            s = assembly.external(root,item,api)
            self.assertEqual((s[5],s[6]["start_frame"]),(61,1))
            self.assertAlmostEqual(s[4],60000/1001)
            vid["start_time"] = "0.3"
            with self.assertRaises(ValueError):
                assembly.external(root,item,api)
            vid["start_time"] = "0.0"
            audio["duration"] = "0.5"
            with self.assertRaises(ValueError):
                assembly.external(root,item,api)
            audio["duration"] = "1.0"
            path.write_bytes(b"other")
            with self.assertRaises(ValueError):
                assembly.external(root,item,api)

    def test_caption_rows_only(self):
        y = np.full((1080,1920),16,np.uint8)
        y[-63:-53,90:890] = 201
        clean, full = checks.border_luma(y,116,True)
        self.assertEqual(clean,16)
        self.assertGreater(full,18)
        self.assertGreater(checks.border_luma(y,116,False)[0],18)
        y[-20:-7] = 88
        self.assertGreater(checks.border_luma(y,116,True)[0],18)
        y[:80] = 205
        self.assertGreater(checks.border_luma(y,116,True)[0],18)

    def test_venue_preserves_impulse_and_stereo(self):
        x = np.zeros((48003,2),np.float32)
        x[6178] = [.92,.31]
        y = venue.isolate(x)
        self.assertEqual(y.shape,x.shape)
        self.assertEqual(y.dtype,np.float32)
        self.assertEqual(np.argmax(y[:,0]),6178)
        self.assertAlmostEqual(float(y[6178,0]/y[6178,1]),.92/.31,places=4)
        self.assertEqual(float(x[3001,1]),0.)
        with self.assertRaises(ValueError):
            venue.isolate(x[:,0])

    def test_gain_preserves_sample_clock(self):
        signal = np.ones((72000, 2), np.float32)
        signal[:, 1] = 0.5
        score = checks.with_gain(lambda data, base: signal.copy())
        np.testing.assert_array_equal(score({}, None), signal)
        y = score({"music_gain": [[0, 0], [1, -12], [1.5, 0]]}, None)
        self.assertEqual(y.shape, signal.shape)
        for i, db in [(0, 0), (24000, -6), (48000, -12), (60000, -6)]:
            np.testing.assert_allclose(y[i], signal[i] * 10 ** (db / 20), rtol=1e-6)
        for points in ([[0, 1]], [[0, -61]], [[0, 0], [0, -3]],
                       [[1.6, -6]], [[-1, -1]], [[0, np.nan]], [[1]]):
            with self.subTest(points=points), self.assertRaises(ValueError):
                score({"music_gain": points}, None)

    def test_dialogue_filter_does_not_touch_music(self):
        x = np.ones((2400,2),np.float32)
        edit = SimpleNamespace(data={"venue":["arena"]},
                               sources={"arena":SimpleNamespace(audio=Path("arena.mp4"))})
        read = venue.room_decoder(lambda a:x,edit)
        self.assertIs(x,read("music.flac"))
        self.assertLess(read("arena.mp4").mean(),x.mean())


if __name__ == "__main__":
    unittest.main()
