"""48 kHz 双声道实录剪辑。只处理原始录音和增益，不产生新音源。"""

from __future__ import annotations

import numpy as np
from scipy.ndimage import gaussian_filter1d, maximum_filter1d
from scipy.signal import butter, sosfilt

SR = 48000
MS = SR // 1000


def linear(db):
    return np.power(10.0, np.asarray(db) / 20.0)


def level(y):
    return 20 * np.log10(np.maximum(1e-8, y))


def stereo(x):
    if x.ndim != 2 or x.shape[1] != 2 or not len(x) or x.dtype.kind != "f":
        raise ValueError("需要非空的双声道浮点录音")
    if not np.isfinite(x).all():
        raise ValueError("信号中有非有限值")


def rms_ms(x, peak=False):
    """双声道联动。最后不足一毫秒的部分补零。"""
    stereo(x)
    r = len(x) % MS
    if r:
        x = np.pad(x, ((0, MS - r), (0, 0)))
    y = x.reshape(-1, 2 * MS)
    if peak:
        return np.max(np.abs(y), axis=1)
    return np.sqrt(np.mean(np.square(y), axis=1))


def ride(x, envelope):
    """插值一毫秒间隔的线性增益。分块计算避免长视频占用过多内存。"""
    if len(envelope) != (len(x) + MS - 1) // MS:
        raise ValueError("增益包络长度与录音不符")
    for first in range(0, len(envelope), 8000):
        stop = min(first + 8000, len(envelope))
        part = x[first * MS : stop * MS]
        gain = envelope[first : stop + 1]
        coeff = np.interp(np.arange(len(part)) / MS, np.arange(len(gain)), gain)
        part *= coeff.astype("f")[:, None]
    return x


def fade(x, lead, tail):
    """原地淡化，时长以秒为单位。"""
    for view, t in ((x, lead), (x[::-1], tail)):
        length = min(round(t * SR), len(view))
        if length > 0:
            view[:length] *= (
                np.sin(np.linspace(0, np.pi / 2, length, dtype="f"))[:, None] ** 2
            )
    return x


def voice(x, target=-14.0, floor_db=-44.0):
    """仅调整语音的音量和频响。短促反应保留原速与音色。"""
    stereo(x)
    filt = butter(2, 86, "highpass", fs=SR, output="sos")
    y = sosfilt(filt, x, axis=0).astype("f")
    env = np.sqrt(gaussian_filter1d(rms_ms(y) ** 2, 42).clip(0))
    db = level(env)
    valid = db > floor_db
    if valid.sum() < 55:
        raise ValueError("找不到有效的人声")
    pivot = np.percentile(db[valid], 63)
    boost = np.clip((pivot - db) * 0.61, -9.0, 4.0)
    gate = np.clip((floor_db + 2 - db) * 0.88, 0.0, 18.0)
    gain = target - pivot + gaussian_filter1d(boost - gate, 28)
    return ride(y, linear(gain))


def hit_envelope(points, length, before=55, release=149):
    """毫秒级让位包络。触发时间基于采样号，同帧多条事件只触发一次。"""
    if min(length, before, release) <= 0:
        raise ValueError("时长必须为正")
    curve = np.zeros((length + MS - 1) // MS, dtype="f")
    pulse = np.r_[
        np.linspace(0, 1, before, endpoint=False),
        np.ones(38),
        1 - np.linspace(0, 1, release),
    ].astype("f")
    for p in points:
        if not 0 <= p < length:
            raise ValueError("事件超出轨道")
        start = round(p / MS) - before
        i, j = max(0, start), min(len(curve), start + len(pulse))
        np.maximum(curve[i:j], pulse[i - start : j - start], out=curve[i:j])
    return curve


def duck(music, narration, points, hit_db=2.35, voice_db=3.1):
    if music.shape != narration.shape:
        raise ValueError("配乐和人声长度不一致")
    env = gaussian_filter1d(maximum_filter1d(rms_ms(narration), 216), 79)
    presence = np.clip((level(env) + 43) / 25, 0, 1)
    pressure = hit_envelope(points, len(music))
    return ride(music.copy(), linear(-voice_db * presence - hit_db * pressure))


def ceiling(x, db=-1.9):
    """立体声联动，先看未来峰值再平滑。AAC 编码后的真峰值须另行检查。"""
    top = linear(db)
    peak = rms_ms(x, peak=True)
    hold = maximum_filter1d(peak, 31)
    gain = np.minimum(1.0, top / np.maximum(hold, 1.0e-8))
    soft = gaussian_filter1d(gain, 6.5)
    safe = np.maximum(1.0e-8, maximum_filter1d(peak, 5))
    return ride(x.copy(), np.minimum(soft, top / safe))
