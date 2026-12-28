"""离线测量真实音乐片段的起音，列出匀速节拍候选。不会生成、改写或上传音频。"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import subprocess

import numpy as np
from scipy.signal import butter, find_peaks, sosfilt

SR, HOP = 16000, 80


def onsets(x):
    bands = []
    count = len(x)//HOP
    if count < 800:
        raise ValueError("至少选 4 秒有声段，建议选择节奏稳定的连续乐句")
    for lo, hi in ((30, 135), (150, 480), (1000, 7200)):
        y = sosfilt(butter(3, [lo, hi], fs=SR, btype="bandpass", output="sos"), x)
        envelope = np.sqrt(np.mean(np.square(y[:count*HOP].reshape(-1, HOP)), axis=1))
        delta = np.maximum(0., envelope-np.roll(envelope, 2))
        delta[:3] = 0.
        scale = np.quantile(delta, .992)
        bands.append(np.clip(delta/max(scale, 1e-7), 0., 3.))
    novelty = .5*bands[0]+.3*bands[1]+.2*bands[2]
    index = find_peaks(novelty, distance=14, prominence=.12)[0]
    if len(index) < 6:
        raise ValueError("清晰起音不足，建议换乐段或人工标记")
    return index*HOP/SR, novelty[index]


def rank(times, weights, low=75, high=175):
    if not 40 <= low < high <= 260:
        raise ValueError("BPM 搜索区间需满足 40 ≤ 下限 < 上限 ≤ 260")
    bpms = np.arange(low*10, high*10+1)/10
    sums = []
    for batch in range(0, len(bpms), 48):
        phase = bpms[batch:batch+48, None]*(times/60)
        sums.append(np.exp(phase*(2j*np.pi))@weights/sum(weights))
    z = np.concatenate(sums)
    confidence = np.abs(z)
    alternatives = []
    for key in np.argsort(-confidence):
        bpm = bpms[key]
        if any(abs(bpm-q["bpm"]) < 1.75 for q in alternatives):
            continue
        offset = np.angle(z[key])/(2*np.pi) % 1
        seconds = 60/bpm
        target = offset*seconds
        error = np.abs((times-target+.5*seconds) % seconds-.5*seconds)
        closest = np.flatnonzero(error < min(.045, seconds/7))
        best = closest[np.argmax(weights[closest])] if len(closest) else int(np.argmin(error))
        alternatives.append(dict(bpm=float(bpm), phase_s=round(float(target), 6),
                                 concentration=round(float(confidence[key]), 4),
                                 anchor_s=round(float(times[best]), 6),
                                 hits_within_45ms=int(np.sum(error < .045))))
        if len(alternatives) == 5:
            break
    return alternatives


def scan(path, start, seconds, low, high):
    if (not math.isfinite(start) or start < 0 or not 4 <= seconds <= 180
            or not path.is_file()):
        raise ValueError("需要本地音频文件和 4 至 180 秒的取样区间")
    raw = subprocess.check_output(["ffmpeg", "-v", "error", "-nostdin", "-xerror",
                                   "-ss", str(start), "-i", str(path.resolve()),
                                   "-map", "0:a:0", "-t", str(seconds), "-ac", "1",
                                   "-ar", str(SR), "-f", "f32le", "-"])
    x = np.frombuffer(raw, dtype="<f4")
    t, w = onsets(x)
    choices = rank(t, w, low, high)
    for row in choices:
        row["source_anchor_s"] = round(start+row["anchor_s"], 6)
    with path.open("rb") as f:
        sha = hashlib.file_digest(f, "sha256").hexdigest()
    return dict(sha256=sha, start=start, measured_seconds=len(x)/SR, onsets=len(t),
                candidates=choices, peaks=[[round(float(k)+start, 6), round(float(v), 5)]
                                           for k, v in zip(t, w)],
                note="起音集中度用于排列候选，不能证明第一拍、重拍或段落边界。试听后再选。")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("audio", type=Path)
    p.add_argument("--start", type=float, default=0.)
    p.add_argument("--duration", type=float, default=30.)
    p.add_argument("--low", type=int, default=75)
    p.add_argument("--high", type=int, default=175)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    if a.output.exists():
        raise FileExistsError(a.output)
    result = scan(a.audio, a.start, a.duration, a.low, a.high)
    a.output.parent.mkdir(exist_ok=True, parents=True)
    with a.output.open("x", encoding="utf8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(result["onsets"], "个候选起音。候选 BPM", [row["bpm"] for row in result["candidates"]])


if __name__ == "__main__":
    main()
