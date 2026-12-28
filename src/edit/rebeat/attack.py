"""对原始录音施加短时增益曲线。相邻事件以采样号分界，不做音高或相位变换。"""

from __future__ import annotations

import numpy as np

if __package__:
    from .mixer import SR, level, linear, stereo
else:
    from mixer import SR, level, linear, stereo


def _energy(x):
    return float(level(np.sqrt(np.mean(np.square(x, dtype="f")))))


def shape(game, music, samples, depth=1.0, narration=None):
    """在落点前让出短暂空间，保留实录起音。两个返回值为独立的轨道副本。"""
    stereo(game)
    stereo(music)
    if game.shape != music.shape or not 0 <= depth <= 1.5:
        raise ValueError("轨道长度不匹配或增益强度异常")
    if narration is not None:
        stereo(narration)
        if narration.shape != music.shape:
            raise ValueError("人声轨长度不匹配")
    events = sorted({int(t) for t in samples})
    if events and (events[0] < 0 or events[-1] >= len(game)):
        raise ValueError("落点超出轨道时长")
    a, b = game.copy(), music.copy()
    ms = SR // 1000
    for i, t in enumerate(events):
        left = (t + events[i - 1]) // 2 if i else 0
        right = (t + events[i + 1]) // 2 if i + 1 < len(events) else len(game)
        lo, hi = max(left, t - 106 * ms), min(right, t + 126 * ms)
        if min(t - lo, hi - t) < 5 * ms:
            continue
        before = game[max(lo, t - 36 * ms) : t - 2 * ms]
        after = game[t + 2 * ms : min(hi, t + 30 * ms)]
        if _energy(after) < -52:
            continue
        gap = _energy(after) - _energy(before)
        lift = np.clip((7.0 - gap) * 0.44 + 1.55, 1.15, 3.65)
        # 有解说的重音保留辅音，不切人声。按局部响度再让游戏起音向前。
        spoken = 0.0
        if narration is not None:
            spoken = np.clip((_energy(narration[lo:hi]) + 36) / 20, 0, 1)
            lift += 1.5 * spoken

        # 多个原录瞬态距落点不到三帧时，突出最前沿，控制其余音量。
        def rise(block):
            if len(block) < ms * 4:
                return 0.0
            energy = np.sqrt(
                np.mean(block[: len(block) // ms * ms].reshape(-1, 2 * ms) ** 2, axis=1)
            )
            return float(np.max(energy[3:] - energy[:-3]))

        front = rise(game[t - 2 * ms : min(hi, t + 15 * ms)])
        tail = rise(game[min(hi, t + 15 * ms) : min(hi, t + 49 * ms)])
        control = np.clip(3.0 * (tail / (front + 1e-7) - 0.83), 0, 2.15)
        lift += 0.57 * control
        x = np.arange(lo - t, hi - t) / ms
        # 以相邻事件的中点截断，并将增益平滑回到零。
        rim = np.minimum(np.arange(hi - lo), np.arange(hi - lo)[::-1])
        env = np.minimum(1, rim / (ms * 9)) * depth
        fg = np.interp(
            x,
            [-106, -71, -26, -5, 0, 6, 14, 26, 52, 96, 126],
            [
                0,
                -0.55,
                -3.6,
                -4.2,
                0.0,
                lift,
                lift * 0.85,
                0.55 - control,
                -0.82 - control * 0.65,
                -0.30,
                0,
            ],
        )
        bg = np.interp(
            x,
            [-106, -75, -32, -9, 1, 14, 37, 66, 126],
            [0, -0.66, -1.65, -1.65, 0.54, 0.52, -0.38, -0.15, 0],
        )
        a[lo:hi] *= linear(env * fg).astype("f")[:, None]
        b[lo:hi] *= linear(env * bg).astype("f")[:, None]
    return a, b
