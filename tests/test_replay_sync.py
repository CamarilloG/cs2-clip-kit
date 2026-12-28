import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from edit.sync.audio import assemble, continuous, retime
from edit.sync.clock import Clock, Take


class OriginalRecordingTests(unittest.TestCase):
    def setUp(self):
        self.take = Take("a_pov", "b" * 64, 100, 0)
        self.other = Take("a_cam", "b" * 64, 36, 0.125)
        self.signal = np.random.default_rng(13).normal(0, 0.1, (96000, 2)).astype("f")

    def test_unmodified_at_unit_speed(self):
        c = Clock([[45, 108], [105, 172]], self.take, self.take)
        a = retime(c, self.signal)
        np.testing.assert_array_equal(a, self.signal[6000:54000])
        self.assertEqual(c.record()["samples"], [36000, 84000])

    def test_same_tick_different_take_offsets(self):
        c = Clock([[0, 100], [30, 130], [60, 164]], self.other, self.take)
        x = c.sample_positions(0, c.size)[:: c.step] / c.rate
        np.testing.assert_allclose(c.picture_seconds() - x, 1.125)
        self.assertAlmostEqual(x[30], 30 / 64)

    def test_curved_speed_keeps_instant_of_real_sound(self):
        c = Clock([[45, 106], [61, 122], [72, 130], [96, 168]], self.take, self.take)
        a = np.zeros_like(self.signal)
        a[16500, 0], a[22500, 1] = 1, 0.5
        data = retime(c, a)
        self.assertEqual(np.argmax(data[:, 0]), (61 - 45) * 800)
        self.assertEqual(np.argmax(data[:, 1]), (72 - 45) * 800)

    def test_no_audio_events_added(self):
        c = Clock([[0, 110], [20, 119], [60, 172]], self.take, self.take)
        self.assertEqual(np.max(np.abs(retime(c, np.zeros_like(self.signal)))), 0)

    def test_hermite_and_block_boundaries(self):
        c = Clock(
            [[0, 102, 0.35], [15, 118, 1.0], [23, 129, 0.84]], self.take, self.take
        )
        np.testing.assert_allclose(
            retime(c, self.signal, block=311),
            retime(c, self.signal, block=8000),
            atol=1e-6,
        )

    def test_switch_picture_keep_sound(self):
        c = Clock([[0, 100], [30, 132]], self.take, self.take)
        d = Clock([[30, 132], [60, 164]], self.other, self.take)
        self.assertTrue(continuous(c, d))
        z = assemble([c, d], lambda s: self.signal, 60)
        np.testing.assert_array_equal(z[22500:25700], self.signal[22500:25700])
        self.assertAlmostEqual(z[0, 0], 0)
        self.assertAlmostEqual(z[-1, 1], 0)

    def test_cut_and_gap(self):
        c = Clock([[4, 101], [19, 117]], self.take, self.take)
        d = Clock([[28, 151], [43, 167]], self.take, self.take)
        z = assemble([c, d], lambda s: self.signal, 48)
        self.assertFalse(continuous(c, d))
        self.assertTrue(np.all(z[:3200] == 0))
        self.assertTrue(np.all(z[19 * 800 : 28 * 800] == 0))
        self.assertTrue(np.all(z[43 * 800 :] == 0))

    def test_picture_and_stereo_agree_at_every_frame_across_wraps(self):
        c = Clock(
            [[5, 108, 0.85], [39, 130, 0.78], [84, 183, 1.0]],
            self.other,
            self.take,
        )
        offsets = np.arange(0, c.size, c.step)
        sampled = c.sample_positions(0, c.size)[offsets] / c.rate
        np.testing.assert_allclose(
            c.picture_seconds() - self.other.offset + self.other.start_tick / 64,
            sampled - self.take.offset + self.take.start_tick / 64,
            atol=1e-10,
        )
        stereo = self.signal.copy()
        stereo[:, 1] = -stereo[:, 0]
        y = retime(c, stereo, block=773)
        np.testing.assert_array_equal(y[:, 0], -y[:, 1])

    def test_skip_in_source_is_a_real_boundary(self):
        a = Clock([[0, 110], [15, 126]], self.take, self.take)
        b = Clock([[15, 137], [45, 169]], self.take, self.take)
        self.assertFalse(continuous(a, b))
        data = assemble([a, b], lambda _: np.ones_like(self.signal), 45)
        np.testing.assert_array_equal(data[11999:12001], np.zeros((2, 2)))
        np.testing.assert_allclose(data[13500], [1.0, 1.0])

    def test_out_of_range_and_invalid_media(self):
        c = Clock([[0, 110], [15, 126]], self.take, self.take)
        for t in (self.signal[:, :1], self.signal.astype("int16"), self.signal[:0]):
            with self.assertRaises(ValueError):
                retime(c, t)
        for a, b in [(-1, 3), (10, 0), (0, c.size + 1)]:
            with self.assertRaises(ValueError):
                c.sample_positions(a, b)
        for rate in [0, 47999, -48000]:
            with self.assertRaises(ValueError):
                Clock([[0, 110], [15, 126]], self.take, self.take, rate=rate)

    def test_reject_cross_game_audio_or_missing_digest(self):
        with self.assertRaises(ValueError):
            Clock([[0, 100], [60, 164]], self.take, Take("b", "c" * 64, 100, 0))
        with self.assertRaises(ValueError):
            Take("b", "", 0, 0)

    def test_reject_bad_clocks(self):
        for rows in (
            [[0, 30], [60, 29]],
            [[0, 30], [0, 39]],
            [[0, 30, 1], [60, 31, 2]],
            [[0, 30], [1.3, 50]],
            [[0, 30], [1, float("nan")]],
        ):
            with self.assertRaises(ValueError):
                Clock(rows, self.take, self.take)

    def test_reject_unavailable_and_overlapping_audio(self):
        for pts in ([[0, 99], [20, 123]], [[0, 199], [60, 270]]):
            with self.assertRaises(ValueError):
                retime(Clock(pts, self.take, self.take), self.signal)
        c = Clock([[0, 100], [30, 132]], self.take, self.take)
        with self.assertRaises(ValueError):
            assemble([c, c], lambda s: self.signal, 60)


if __name__ == "__main__":
    unittest.main()
