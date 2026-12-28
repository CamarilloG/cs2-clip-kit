"""同一条回放曲线控制逐帧取景与立体声采样。本模块无网络和游戏依赖。"""

import math
import re
from dataclasses import dataclass

import numpy as np
from scipy.interpolate import CubicHermiteSpline, PchipInterpolator


@dataclass(frozen=True)
class Take:
    """一条本机录制的时间基准，offset 为起始 tick 对应的实录秒数。"""

    name: str
    demo_sha256: str
    start_tick: int
    offset: float
    tick_rate: int = 64

    def __post_init__(self):
        if not self.name or not re.fullmatch("[a-f0-9]{64}", self.demo_sha256):
            raise ValueError("录制 ID 或回放摘要无效")
        if not math.isfinite(self.offset) or self.start_tick < 0 or self.tick_rate <= 0:
            raise ValueError("录制时钟无效")

    def seconds(self, ticks):
        return (
            np.asarray(ticks, dtype=np.float64) - self.start_tick
        ) / self.tick_rate + self.offset


class Clock:
    """坐标为 [成片帧, 回放 tick, 可选速度倍率]。出帧和出采样均不含终点。"""

    def __init__(self, anchors, picture: Take, sound: Take, fps=60, rate=48000):
        if (
            picture.demo_sha256 != sound.demo_sha256
            or picture.tick_rate != sound.tick_rate
        ):
            raise ValueError("画面与声音必须来自同一份回放")
        if not all(type(k) is int and k > 0 for k in (fps, rate)) or rate % fps:
            raise ValueError("音频采样率必须是帧率的整数倍")
        a = np.asarray(anchors, dtype=np.float64)
        if (
            a.ndim != 2
            or a.shape[1] not in (2, 3)
            or a.shape[0] < 2
            or not np.isfinite(a).all()
        ):
            raise ValueError("需要至少两个有效时间锚点")
        if a[0, 0] < 0 or not np.equal(a[:, 0], np.floor(a[:, 0])).all():
            raise ValueError("帧号必须是非负整数")
        if np.any(np.diff(a[:, :2], axis=0) <= 0):
            raise ValueError("镜头内的帧与 tick 均须递增")
        self.picture, self.sound = picture, sound
        self.fps, self.rate, self.step = fps, rate, rate // fps
        self.start, self.stop = int(a[0, 0]), int(a[-1, 0])
        x, y = a[:, 0], a[:, 1]
        if a.shape[1] == 2:
            self.curve = PchipInterpolator(x, y, extrapolate=False)
        else:
            self.curve = CubicHermiteSpline(
                x, y, a[:, 2] * picture.tick_rate / fps, extrapolate=False
            )
        derivative = self.curve.derivative()
        extra = derivative.derivative().roots(extrapolate=False)
        speeds = (
            derivative(np.r_[x, extra[np.isfinite(extra)]]) * fps / picture.tick_rate
        )
        if speeds.min() < -1e-6:
            raise ValueError("速度曲线含反向片段")
        self.low, self.high = float(speeds.min()), float(speeds.max())

    def picture_seconds(self):
        return self.picture.seconds(self.curve(np.arange(self.start, self.stop)))

    def sample_positions(self, begin, stop):
        """参数是镜头内相对采样号。返回未量化的原录采样位置。"""
        if not 0 <= begin <= stop <= self.size:
            raise ValueError("超出镜头采样范围")
        frames = self.start + np.arange(begin, stop, dtype=np.float64) / self.step
        return self.sound.seconds(self.curve(frames)) * self.rate

    @property
    def size(self):
        return (self.stop - self.start) * self.step

    def record(self):
        ticks = self.curve([self.start, self.stop])
        return {
            "frames": [self.start, self.stop],
            "samples": [self.start * self.step, self.stop * self.step],
            "ticks": ticks.tolist(),
            "picture": self.picture.name,
            "sound": self.sound.name,
            "sha256": self.picture.demo_sha256,
            "picture_seconds": self.picture.seconds(ticks).tolist(),
            "sound_seconds": self.sound.seconds(ticks).tolist(),
            "speed_range": [self.low, self.high],
        }
