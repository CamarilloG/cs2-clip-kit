"""音乐轨保持原速。游戏音以瞬态为锚，在实录的相邻波形之间交叉淡化。"""
from __future__ import annotations

import argparse
from functools import lru_cache
import hashlib
import json
from pathlib import Path

import numpy as np
from scipy.io import wavfile
from scipy.ndimage import gaussian_filter1d, maximum_filter1d
from scipy.signal import find_peaks

if __package__:
    from .timeline import Edit, SR, FPS, decode_audio
else:
    from timeline import Edit, SR, FPS, decode_audio


def gain(db):
    return 10.0**(db/20.0)


def fade(data, a, b):
    for samples, view in ((a, data), (b, data[::-1])):
        n = min(len(data), round(samples*SR))
        if n:
            view[:n] *= np.sin(np.linspace(0, np.pi/2, n))[:, None]**2


def score(data, base):
    length = round(data["frames"] * SR/FPS)
    output = np.zeros((length, 2), dtype="f")
    known = {}
    for item in data["music"]:
        path = base / item["file"]
        if path not in known:
            with path.open("rb") as f:
                sha = hashlib.file_digest(f, "sha256").hexdigest()
            known[path] = sha.lower()
        if known[path] != item["sha256"].lower():
            raise ValueError(f"配乐版本不相符 {path}")
        start = round(item["at"]*SR)
        n = round(item["length"]*SR)
        if start < 0 or start+n > length+1 or n <= 0 or item["start"] < 0:
            raise ValueError("原曲超出时间线")
        a = decode_audio(path, item["start"], item["length"]).copy()
        if abs(n-len(a)) > 8:
            raise ValueError(f"配乐时长不足 {path}, {len(a)} / {n}")
        a *= gain(item["db"])
        fade(a, *item["fade"])
        n = min(len(a), length-start, n)
        output[start:start+n] += a[:n]
    return output


def transients(x):
    """每毫秒的短时能量。只让原录里的瞬态成为声音锚点。"""
    n = SR//1000
    data = x[:len(x)//n*n].reshape((-1, n*2))
    env = gaussian_filter1d(np.sqrt(np.mean(data**2, axis=1)), 1.5)
    delta = np.maximum(0, env-np.roll(env, 6))
    delta[:6] = 0
    threshold = max(.012, float(np.quantile(delta, .99))*.28)
    return np.maximum(0, find_peaks(delta, distance=44, prominence=threshold)[0]-2) * n


def retime(x, indices, accents):
    """保留音高及双声道相位。相邻瞬态之间只在尾音做拼接，不重复下一次起音。"""
    n = len(indices)
    if not n:
        return x[:0].copy()
    lo, hi = indices[0], indices[-1]
    if not lo < hi or lo < -1 or hi >= len(x):
        raise ValueError(f"声音取样范围无效 {lo:.3f}..{hi:.3f} / {len(x)}")
    # 在短片段内，真实直读可避免对极近的两次起音做额外重排。
    if abs(hi-lo-n+1) < SR*.004 and np.max(abs(indices - np.arange(n) - lo)) < SR*.006:
        origin = max(0, min(round(lo), len(x)-n))
        if origin+n <= len(x):
            return x[origin:origin+n].copy()
    src = [lo]
    for a in accents:
        if a > src[-1] + SR*.023 and a < hi-SR*.015:
            src.append(float(a))
    src.append(hi)
    dst = np.interp(src, indices, np.arange(n)).round().astype(int)
    dst[-1] = n
    result = np.empty((n, 2), dtype="f")
    for a, b, start, stop in zip(src, src[1:], dst, dst[1:]):
        count = stop-start
        if count <= 0:
            continue
        size = b-a
        i = np.arange(count)
        if count > 1.06*size:
            # 轻微拉伸时保留前 40 ms 的原速波形，长慢镜用较安静的后半段衰减。
            keep = min(.60*size, .042*SR)
            tail = np.minimum(1, np.maximum(0, (i-keep)/(count-keep)))
            src_idx = a + np.where(i < keep, i, keep+(size-keep)*tail)
            weights = 1 - .62 * tail**1.3 * min(1, (count-size)/max(1, size))
        else:
            src_idx = a + i
            weights = np.ones(count)
        current = sample(x, src_idx)
        # 以真实尾音连接下一次起音。
        width = max(1, min(count//3, int(size*.25), round(.012*SR)))
        end_wave = sample(x, b - np.arange(width, 0, -1))
        t = np.sin(np.linspace(0, np.pi*.5, width))[:, None]**2
        current[-width:] += t*(end_wave-current[-width:])
        result[start:stop] = current*weights[:, None]
    return result


def sample(x, pos):
    idx = np.clip(pos, 0, len(x)-1.000001)
    i = idx.astype(np.int64)
    return x[i] + (x[i+1]-x[i])*(idx-i)[:, None].astype("f")


def audio_spans(cuts):
    """同一录音在画面切换时继续播放。只在原始时间或声源发生跳变时做淡化。"""
    span = []
    for cut in cuts:
        if span:
            prev = span[-1]
            same = (prev.data.get("sound", prev.src) == cut.data.get("sound", cut.src)
                    and abs(float(prev.curve(prev.stop))-cut.ticks[0]) < 1.e-6
                    and not cut.data.get("mute") and "edge" not in prev.data and "edge" not in cut.data)
            if not same:
                yield span
                span = []
        if not cut.data.get("mute"):
            span.append(cut)
    if span:
        yield span


def location_audio(edit):
    out = np.zeros((edit.frames * (SR//FPS), 2), np.float32)

    @lru_cache(3)
    def read(name):
        audio = decode_audio(edit.sources[name].audio)
        return audio, transients(audio)

    for group in audio_spans(edit.cuts):
        head, tail = group[0], group[-1]
        name = head.data.get("sound", head.src)
        src = edit.sources[name]
        x, accents = read(name)
        start, end = head.start * (SR//FPS), tail.stop * (SR//FPS)
        positions = np.empty(end-start, np.float64)
        volumes = np.empty(end-start, np.float32)
        for c in group:
            i, j = c.start*(SR//FPS)-start, c.stop*(SR//FPS)-start
            positions[i:j] = src.seconds(c.curve(c.start+np.arange(j-i)*FPS/SR))*SR
            v = gain(c.data.get("db", -6.))
            volumes[i:j] = v
            if i:
                r = min(i, j-i, round(.009*SR))
                volumes[i-r:i+r] = np.linspace(volumes[i-1], v, 2*r)
        piece = retime(x, positions, accents)
        piece *= volumes[:, None]
        fade(piece, *head.data.get("edge", [.009, .023]))
        out[start:end] = piece
    fade(out, .28, .70)
    read.cache_clear()
    return out


def master(music, game):
    """游戏声引起的音乐衰减最多约 1.8 dB。双声道共用限幅包络。"""
    grain = SR//1000
    length = len(game)
    padded = np.pad(game, ((0, -length % grain), (0, 0)))
    peaks = np.abs(padded).reshape(-1, grain*2).max(axis=1)
    env = gaussian_filter1d(maximum_filter1d(peaks, 76), 20)
    g = np.interp(np.arange(length)/grain, np.arange(len(peaks)), np.clip(env/.40, 0, 1))
    mixed = music * (1.0-.18*g[:, None].astype("f")) + game
    amp = np.abs(mixed).max(axis=1)
    near = maximum_filter1d(amp, SR//24)
    target = np.minimum(1., gain(-1.65)/np.maximum(near, 1e-5))
    smoothed = gaussian_filter1d(target[::grain], 6)
    smoothed = np.interp(np.arange(length)/grain, np.arange(len(smoothed)), smoothed).astype("f")
    limit = np.minimum(smoothed, gain(-1.5)/np.maximum(amp, 1e-5))
    return mixed*limit[:, None]


def mix(edit, dest):
    dest.mkdir(exist_ok=True, parents=True)
    music = score(edit.data, edit.base)
    game = location_audio(edit)
    trim = float(edit.data.get("trim_db", 0.))
    if not -24 <= trim <= 0:
        raise ValueError("总线衰减应在 -24 到 0 dB 之间")
    output = master(music, game)*gain(trim)
    for name, arr in (("music", music), ("game", game), ("mix", output)):
        wavfile.write(dest/(name+".wav"), SR, arr.astype("<f4"))
        print(name, len(arr), "dBFS", round(20*np.log10(max(1e-8, abs(arr).max())), 3),
              "RMS", round(20*np.log10(max(1e-8, np.mean(arr**2)**.5)), 3))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("script", type=Path)
    ap.add_argument("output", type=Path)
    args = ap.parse_args()
    mix(Edit(args.script), args.output)
