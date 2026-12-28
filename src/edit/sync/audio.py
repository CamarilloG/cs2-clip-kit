"""只在一次录制内按画面的时间曲线采样，左右声道共用位置。"""

from collections.abc import Callable, Iterable

import numpy as np

from .clock import Clock, Take


def _read(pcm, x, speeds, radius):
    # 变速时使用逐样本变化的带宽。标准速度且落在整数采样时直通。
    nearest = x.round().astype(np.int64)
    if speeds.max() <= 1.000001 and np.max(np.abs(x - nearest)) < 1e-6:
        return pcm[nearest]
    center = np.floor(x).astype(np.int64)
    factor = 1 / np.maximum(1.0, speeds)
    total = np.zeros(len(x), dtype=np.float64)
    output = np.zeros((len(x), 2), dtype=np.float64)
    for tap in range(1 - radius, radius + 1):
        indices = center + tap
        d = x - indices
        # 对截断 sinc 乘余弦窗，边界处只归一化存在的样本。
        weights = np.sinc(d * factor) * (0.5 + 0.5 * np.cos(np.pi * d / radius))
        weights *= (indices >= 0) & (indices < len(pcm))
        output += pcm[np.clip(indices, 0, len(pcm) - 1)] * weights[:, None]
        total += weights
    return output / total[:, None]


def retime(clock: Clock, pcm, *, block=32768, radius=8):
    """使用与 Clock.rate 相同的双声道浮点原录。不会替换声音或平移强起音。"""
    if pcm.ndim != 2 or pcm.shape[1] != 2 or pcm.dtype.kind != "f" or not len(pcm):
        raise ValueError("需要浮点双声道原录")
    if not all(type(i) is int and i > 0 for i in (block, radius)) or radius < 2:
        raise ValueError("无效的分块或采样窗口")
    y = np.empty((clock.size, 2), np.float32)
    derivative = clock.curve.derivative()
    for low in range(0, len(y), block):
        high = min(low + block, len(y))
        x = clock.sample_positions(low, high)
        if x[0] < -1e-6 or x[-1] > len(pcm) - 1 + 1e-6:
            raise ValueError(f"原录不足 {clock.sound.name} {x[0]}…{x[-1]} / {len(pcm)}")
        f = clock.start + np.arange(low, high) / clock.step
        speed = derivative(f) * clock.fps / clock.sound.tick_rate
        y[low:high] = _read(pcm, x, speed, radius)
    if not np.isfinite(y).all():
        raise ValueError("原录含无效样本")
    return y


def continuous(a: Clock, b: Clock):
    return (
        a.stop == b.start
        and a.rate == b.rate
        and a.fps == b.fps
        and a.sound == b.sound
        and abs(a.curve(a.stop) - b.curve(b.start)) < 1e-6
    )


def assemble(
    spans: Iterable[Clock],
    read: Callable[[Take], np.ndarray],
    frames: int,
    *,
    fade_seconds=0.015,
):
    """只接收回放镜头。实拍段及空隙保留静音，切换同一回放的机位时不截短连续原声。"""
    clips = list(spans)
    if not clips or frames <= 0 or not 0 <= fade_seconds <= 0.5:
        raise ValueError("需要有效的录制、片长和淡化时间")
    first = clips[0]
    for i, c in enumerate(clips):
        if c.rate != first.rate or c.fps != first.fps:
            raise ValueError("成片时钟不一致")
        if c.stop > frames or (i and c.start < clips[i - 1].stop):
            raise ValueError("镜头重叠、倒序或越界")
    out = np.zeros((frames * first.step, 2), dtype=np.float32)
    for i, c in enumerate(clips):
        data = retime(c, read(c.sound))
        n = min(len(data) // 2, round(fade_seconds * c.rate))
        if n:
            fade = np.sin(np.linspace(0, np.pi / 2, n)) ** 2
            if not i or not continuous(clips[i - 1], c):
                data[:n] *= fade[:, None]
            if i + 1 == len(clips) or not continuous(c, clips[i + 1]):
                data[-n:] *= fade[::-1, None]
        out[c.start * c.step : c.stop * c.step] = data
    return out
