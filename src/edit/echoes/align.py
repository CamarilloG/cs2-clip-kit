"""从回放事件与立体声实录估计起点偏差。只生成校准报告，不改录制和剪辑表。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
from scipy.ndimage import gaussian_filter1d
from scipy.signal import find_peaks

if __package__:
    from .timeline import HZ, SR, Source, decode_audio
else:
    from timeline import HZ, SR, Source, decode_audio


def fit(x, marks, expected):
    """以 1 ms 步长搜索波形上升沿。匹配数和残差供检查，禁止用孤立峰推断整条音轨。"""
    stride = SR//1000
    rms = np.sqrt((x[:len(x)//stride*stride]**2).reshape(-1, 2*stride).mean(axis=1))
    env = gaussian_filter1d(rms, 2.)
    diff = np.clip(env-np.roll(env, 7), 0, None)
    diff[:7] = 0
    peaks = find_peaks(diff, distance=38, prominence=.011)[0]-2
    ts = np.unique(np.rint(np.asarray(marks)*1000).astype(int))
    ts = ts[(ts+round(expected*1000)>16) & (ts+round(expected*1000)<len(diff)-16)]
    result = {"duration": round(len(x)/SR, 6), "expected": round(expected, 6),
              "count": len(ts), "matched": 0, "offset": round(expected, 6)}
    if not len(peaks) or not len(ts):
        return result
    # 主轨尾部与录制停止 tick 对齐，先验只用于区分周期性重复的瞬态。
    delays = np.arange(-60, 61)+round(expected*1000)
    positions = delays[:, None]+ts[None, :]+2
    v = diff[positions.clip(0, len(diff)-1)]**.65
    v[(positions < 0) | (positions >= len(diff))] = 0
    weights = np.exp(-.5*((delays-expected*1000)/68)**2)
    best = int(delays[np.argmax(weights*v.sum(axis=1))])
    nearest = peaks[np.argmin(np.abs(ts[:, None]+best-peaks[None, :]), axis=1)]
    error = nearest-ts-best
    match = abs(error) <= 12
    result.update(estimate=best/1000, matched=int(sum(match)),
                  residual_ms=[int(z) if abs(z) <= 40 else None for z in error])
    if sum(match) >= 2 and abs(best-expected*1000) < 30:
        result["offset"] = best/1000
    return result


def report(root, anchors):
    out = {}
    for key, ticks in anchors.items():
        source = Source.load(root / key, {})
        times = (np.array(ticks)-source.meta["start_tick"])/HZ
        out[key] = fit(decode_audio(source.audio), times, source.offset)
        print(key, *(out[key][k] for k in ["count", "matched", "expected", "offset"]), flush=True)
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("takes", type=Path)
    ap.add_argument("anchors", type=Path, help="每段原录对应的事件 tick 数组")
    ap.add_argument("result", type=Path)
    args = ap.parse_args()
    data = report(args.takes, json.loads(args.anchors.read_bytes()))
    args.result.write_text(json.dumps(data, indent=2), encoding="utf8")
