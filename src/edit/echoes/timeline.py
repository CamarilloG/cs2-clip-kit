"""以整数成片帧及原始回放 tick 为标尺，保存每个事件的源时间和成片时间。"""
from __future__ import annotations

import csv
from dataclasses import dataclass
from fractions import Fraction
import json
import math
from pathlib import Path
import subprocess

import numpy as np
from scipy.interpolate import CubicHermiteSpline, PchipInterpolator

FPS = 60
HZ = 64
SR = 48000


def probe(path):
    info = subprocess.check_output([
        "ffprobe", "-v", "error", "-show_entries",
        "stream=codec_type,codec_name,width,height,nb_frames,start_time,duration,avg_frame_rate,"
        "color_space,color_transfer,color_primaries,sample_rate,channels:format=duration",
        "-of", "json", str(path)])
    rep = json.loads(info)
    return {d["codec_type"]: d for d in rep["streams"]}


def decode_audio(path, start=0., seconds=None):
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-threads", "2"]
    if start:
        cmd += ["-ss", f"{start:.8f}"]
    cmd += ["-i", str(path)]
    if seconds is not None:
        cmd += ["-t", f"{seconds:.8f}"]
    cmd += ["-vn", "-ac", "2", "-ar", str(SR), "-f", "f32le", "-"]
    return np.frombuffer(subprocess.check_output(cmd), "<f4").reshape(-1, 2)


def time_curve(points):
    """切点共享同一输出时钟。三列时第三列为源秒/输出秒的切线，允许在指定帧急停。"""
    arr = np.asarray(points, dtype=float)
    if (arr.ndim != 2 or len(arr) < 2 or arr.shape[1] not in (2, 3)
            or not np.isfinite(arr).all() or (np.diff(arr[:, :2], axis=0) <= 0).any()):
        raise ValueError(f"时间锚点应严格递增 {points}")
    x, y = arr[:, 0], arr[:, 1]
    if not np.array_equal(x, x.round()):
        raise ValueError("输出锚点必须为整数帧")
    if arr.shape[1] == 2:
        curve = PchipInterpolator(x, y, extrapolate=False)
    else:
        curve = CubicHermiteSpline(x, y, arr[:, 2]*HZ/FPS, extrapolate=False)
    derivative = curve.derivative()
    extrema = derivative.derivative().roots(extrapolate=False)
    speed = derivative(np.r_[x, extrema[np.isfinite(extrema)]]) * FPS/HZ
    if np.min(speed) < -1e-5:
        raise ValueError(f"变速曲线使画面倒放 {points}")
    return curve


@dataclass
class Source:
    name: str
    movie: Path
    depth: Path | None
    audio: Path
    fps: float
    count: int
    meta: dict
    offset: float

    @classmethod
    def load(cls, folder: Path, options):
        data = json.loads((folder/"record_meta.json").read_bytes())
        plan = data["plan"]
        take = folder / Path(data["streams"]["take_dir"].replace("\\", "/")).name
        movie, depth, audio = take/"beauty/video.mp4", take/"depth/video.mp4", take/"audio.wav"
        v = probe(movie)["video"]
        fps = float(Fraction(v["avg_frame_rate"]))
        count = int(v["nb_frames"])
        if (v["width"], v["height"]) != (1920, 1080) or fps != data["fps"] or count < 2:
            raise ValueError(f"原录尺寸或帧率异常 {movie}")
        if not data.get("clean_hud") or int(plan.get("tickrate", 0)) != HZ:
            raise ValueError(f"需要无界面的 64 tick 原录 {folder}")
        if plan.get("depth") and not depth.exists():
            raise ValueError(f"丢失预定深度流 {folder}")
        if depth.exists():
            z = probe(depth)["video"]
            if any(z[k] != v[k] for k in ("width", "height", "nb_frames", "avg_frame_rate")):
                raise ValueError(f"深度流与主录不同步 {folder}")
        else:
            depth = None
        sound = probe(audio)["audio"]
        if abs(float(sound["duration"])-count/fps) > .10 or int(sound["channels"]) != 2:
            raise ValueError(f"音画时长或声道异常 {folder}")
        offset = count/fps - (plan["end_tick"]-plan["start_tick"])/HZ
        offset = float(options.get("offset", offset))
        if not math.isfinite(offset) or abs(offset) > .5:
            raise ValueError(f"需重新校准 {folder} {offset}")
        if options.get("sha256") and plan.get("demo_sha256") != options["sha256"]:
            raise ValueError(f"原始比赛不匹配 {folder}")
        return cls(folder.name, movie, depth, audio, fps, count, plan, offset)

    def seconds(self, tick):
        return (tick - self.meta["start_tick"])/HZ + self.offset


class Cut:
    def __init__(self, item):
        self.data = item
        self.src = item["src"]
        self.curve = time_curve(item["keys"])
        self.start, self.stop = int(self.curve.x[0]), int(self.curve.x[-1])
        self.duration = self.stop - self.start
        m = item.get("match", [0, 0])
        if (not isinstance(m, list) or len(m) != 2 or any(type(v) is not int or v < 0 for v in m)
                or sum(m) > self.duration or (any(m) and not item.get("sound"))):
            raise ValueError(f"叠化长度或匹配源无效 {self.src} {m}")
        self.frames = np.arange(self.start, self.stop)
        self.ticks = self.curve(self.frames)
        self.speed = self.curve.derivative()(self.frames) * FPS/HZ

    def at(self, tick):
        """返回亚帧位置。音频保留亚帧精度，画面仅在最终显示时取整。"""
        roots = self.curve.solve(tick, extrapolate=False)
        good = roots[np.isfinite(roots) & (roots >= self.start-.00001) & (roots <= self.stop+.00001)]
        if not len(good):
            raise ValueError(f"{self.src} 不包含 {tick}")
        return float(good[0])

    def check(self, src):
        sec = src.seconds(self.ticks)
        if sec[0] < -1e-5 or sec[-1]*src.fps > src.count-1 + 1e-4:
            raise ValueError(f"源越界 {self.start} {self.src} {sec[0]:.3f}..{sec[-1]:.3f} / {src.count/src.fps}")
        if self.data.get("backlight") and (not src.depth or not self.data.get("lens", 1)):
            raise ValueError(f"缺少剪影需要的深度流 {self.src}")
        for shot in src.meta.get("cameras", [])[1:]:
            boundary = shot[0][0]
            if self.ticks[0] < boundary <= self.ticks[-1]:
                raise ValueError(f"意外跨越机位 {self.src} {self.start} @ {boundary}")


class Edit:
    def __init__(self, script, sources=True):
        self.path = Path(script).resolve()
        self.base = self.path.parent
        self.data = json.loads(self.path.read_bytes())
        self.cuts = [Cut(d) for d in self.data["cuts"]]
        pos = 0
        for cut in self.cuts:
            if cut.start != pos:
                raise ValueError(f"时间线断裂或重叠 {cut.src} {pos} / {cut.start}")
            pos = cut.stop
        if not pos or pos != self.data["frames"]:
            raise ValueError("总帧数不符")
        self.frames = pos
        self.events = self.data["events"]
        for ev in self.events:
            if (type(ev["frame"]) is not int or not 0 <= ev["frame"] < pos
                    or not math.isfinite(ev["time"]) or abs(ev["time"]*FPS-ev["frame"]) > .50001):
                raise ValueError(f"事件时间不在目标帧 {ev}")
            cut = next(c for c in self.cuts if c.start <= ev["frame"] < c.stop)
            if cut.src != ev["src"] or abs(cut.at(ev["tick"])-ev["frame"]) > .51:
                raise ValueError(f"事件画面与落点不符 {ev}")
        self.sources = {}
        if sources:
            for name, opt in self.data["sources"].items():
                src = Source.load(self.base / self.data["takes"] / name, opt)
                self.sources[name] = src
            for cut in self.cuts:
                src = self.sources[cut.src]
                cut.check(src)
                if "sound" in cut.data:
                    alt = self.sources[cut.data["sound"]]
                    if (not src.meta.get("demo_sha256")
                            or alt.meta.get("demo_sha256") != src.meta["demo_sha256"]):
                        raise ValueError(f"不能串用不同回放的声音 {cut.src} {alt.name}")
                    if any(cut.data.get("match", [])):
                        ends = alt.seconds(cut.ticks[[0, -1]])*alt.fps
                        if ends[0] < 0 or ends[1] > alt.count-1:
                            raise ValueError(f"叠化源越界 {alt.name}")

    def log(self, dest):
        dest.mkdir(exist_ok=True, parents=True)
        with (dest/"cuts.csv").open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(["镜头", "入帧", "出帧（不含）", "秒", "机位", "起始 tick", "结束 tick",
                        "最低倍速", "最高倍速", "入镜方式"])
            for i, c in enumerate(self.cuts):
                w.writerow([i+1, c.start, c.stop, round(c.duration/FPS, 3), c.src,
                            c.ticks[0], c.curve(c.stop).item(), round(min(c.speed), 3),
                            round(max(c.speed), 3), c.data.get("enter", "cut")])
        with (dest/"sync.csv").open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(["画面帧", "成片秒", "配乐段", "节拍", "源机位", "源 tick", "帧取整误差毫秒"])
            for e in self.events:
                w.writerow([e["frame"], round(e["frame"]/FPS, 4), e["track"], e["beat"], e["src"],
                            e["tick"], round((e["frame"]/FPS - e["time"])*1000, 3)])
