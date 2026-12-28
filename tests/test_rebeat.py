"""实录混音、分轨与节拍验收回归。无需模型权重或赛事文件。"""

import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from edit.rebeat import attack, audit, location, mixer, separate


class RebeatTests(unittest.TestCase):
    def setUp(self):
        self.rng = np.random.default_rng(8)
        self.x = self.rng.standard_normal((48000, 2), dtype=np.float32) * 0.02

    def test_stft_preserves_stereo(self):
        x = self.x[: 32 * 1024]
        spec = separate.stft(x, 7680, 1024)
        np.testing.assert_allclose(x, separate.inverse(spec, 7680, 1024), atol=1e-6)

    def test_track_is_not_regenerated(self):
        class Echo(separate.Extractor):
            def __init__(self):
                pass

            def chunk(self, x, denoise):
                return x * 0.35

        z = Echo()
        x = self.x[:24913]
        vox, bed = z.separate(x)
        self.assertEqual(vox.shape, x.shape)
        np.testing.assert_allclose(vox + bed, x, atol=1.0e-7)
        np.testing.assert_array_equal(
            sum(z.separate(np.zeros_like(x))), np.zeros_like(x)
        )
        with self.assertRaises(ValueError):
            z.separate(self.x[:, 0])
        with self.assertRaises(ValueError):
            z.separate(self.x, overlap=0.9)

    def test_witness_can_never_leak_on_its_own(self):
        other = self.x[:, 0]
        out = location.direct(np.zeros_like(other), other)
        self.assertEqual(float(abs(out).max()), 0.0)
        with self.assertRaises(ValueError):
            location.direct(other, other[:-5])
        with self.assertRaises(ValueError):
            location.direct(other, other, other[:-5])

    def test_delay_sign_and_length(self):
        x = self.x[:, 0]
        lag, score = location.refine(x, np.roll(x, 897))
        self.assertEqual(lag, 897)
        self.assertGreater(score, 0.9)
        with self.assertRaises(ValueError):
            location.refine(x, x[:87])

    def test_ceiling_preserves_balance_and_limits_peaks(self):
        x = self.x[:31805].copy()
        x[:, 1] = x[:, 0] * 0.5
        x[[0, 363, 7344, -1]] *= 1200
        y = mixer.ceiling(x, -2.0)
        self.assertLessEqual(abs(y).max(), mixer.linear(-2.0) + 1.0e-6)
        np.testing.assert_allclose(y[:, 0] * 0.5, y[:, 1], atol=1.0e-7)
        self.assertEqual(x.shape, y.shape)
        self.assertGreater(abs(x).max(), 1.0)

    def test_speech_timing_and_silence_detection(self):
        y = mixer.voice(self.x)
        self.assertEqual(y.shape, self.x.shape)
        with self.assertRaises(ValueError):
            mixer.voice(np.zeros_like(self.x))

    def test_single_hit_for_double_event(self):
        v = np.zeros_like(self.x)
        y = mixer.duck(self.x, v, [18000, 18000, 0, 47999])
        z = mixer.duck(self.x, v, [0, 18000, 47999])
        np.testing.assert_array_equal(y, z)
        self.assertLess(abs(y[18000, 1]), abs(self.x[18000, 1]))
        with self.assertRaises(ValueError):
            mixer.duck(self.x, v, [len(v)])

    def test_envelope_does_not_introduce_audio(self):
        original = self.x.copy()
        a, b = attack.shape(self.x, self.x, [0, 24000, 24001, 47999], narration=self.x)
        self.assertTrue(np.isfinite(a + b).all())
        np.testing.assert_array_equal(original, self.x)
        v = np.zeros_like(self.x)
        silent = attack.shape(v, v, [7000, 20000, 30000])
        for x in silent:
            np.testing.assert_array_equal(v, x)
        with self.assertRaises(ValueError):
            attack.shape(v, v, [-1])

    def test_shape_strength_distinct_and_idempotent_event(self):
        a, b = attack.shape(self.x, self.x, [24000])
        c, d = attack.shape(self.x, self.x, [24000, 24000])
        np.testing.assert_array_equal(a, c)
        np.testing.assert_array_equal(b, d)
        self.assertGreater(abs(a[24300, 0]), abs(self.x[24300, 0]))
        self.assertLess(abs(b[22500, 0]), abs(self.x[22500, 0]))
        x, y = attack.shape(self.x, self.x, [24000], depth=0)
        np.testing.assert_array_equal(x, self.x)
        np.testing.assert_array_equal(y, self.x)

    def test_audit_offset_and_order(self):
        x = np.zeros_like(self.x)
        x[24000:25800] = 0.23
        hit = {"frame": 30, "time": 0.506}
        y = audit.events(x, self.x, [hit, hit])
        self.assertEqual(len(y), 2)
        self.assertEqual(y[0]["offset_ms"], -6.0)
        self.assertLessEqual(abs(y[0]["rise_ms"]), 6)
        self.assertGreater(y[0]["gap_db"], 0)
        self.assertIsNone(audit.edge_offset(x[:9600]))
        with self.assertRaises(ValueError):
            audit.events(x, x, [hit, {"frame": 29, "time": 29 / 60}])
        with self.assertRaises(ValueError):
            audit.events(x, x, [{"frame": 30, "time": 0.51}])
        with self.assertRaises(ValueError):
            audit.events(x, x, [{"frame": 60, "time": 1.0}])
        with self.assertRaises(ValueError):
            audit.events(x, x, [{"frame": 2, "time": float("nan")}])
