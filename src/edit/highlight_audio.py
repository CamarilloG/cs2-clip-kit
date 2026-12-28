"""按视频帧拼接原声、局部压低背景并在 AAC 编码后复测电平。"""
from __future__ import annotations

import math
from pathlib import Path
import re
import subprocess

import numpy as np
import soundfile as sf
from scipy.signal import resample_poly

from highlight_qc import FFMPEG
from highlight_timeline import FPS

RATE = 48000
STEP = RATE // FPS


def _read(path, start, count):
    with sf.SoundFile(path) as f:
        hz = f.samplerate
        f.seek(round(start * hz / RATE))
        data = f.read(math.ceil(count * hz / RATE) + 32, dtype="float32", always_2d=True)
    if len(data) == 0:
        raise ValueError(f"缺少音频 {path}")
    if data.shape[1] == 1:
        data = np.repeat(data, 2, axis=1)
    if data.shape[1] != 2:
        raise ValueError("需要单声道或双声道音轨")
    if hz != RATE:
        data = resample_poly(data, RATE, hz, axis=0)
    if len(data) < count - STEP:
        raise ValueError(f"源音频不足 {path}")
    if len(data) < count:
        data = np.pad(data, ((0, count - len(data)), (0, 0)))
    return data[:count]


def game_track(tl, takes):
    game = np.zeros((tl["frames"] * STEP, 2), np.float32)
    for c in tl["clips"]:
        start, end = c["start"] * STEP, c["end"] * STEP
        x = _read(takes[c["key"]]["audio"], c["src"] * STEP, end - start)
        if np.max(np.abs(x)) < .001:
            raise ValueError(f"{c['key']} 片段无原声")
        fade = np.linspace(0, 1, min(RATE // 100, len(x) // 2))[:, None]
        x[:len(fade)] *= fade
        x[-len(fade):] *= fade[::-1]
        game[start:end] = x
    return game


def duck(n, ranges, floor, attack, release):
    volume = np.ones(n, np.float32)
    for a, b in ranges:
        left, right = max(0, a-attack), min(n, b+release)
        volume[left:a] = np.minimum(volume[left:a], np.linspace(1, floor, a-left))
        volume[a:b] = floor
        volume[b:right] = np.minimum(volume[b:right], np.linspace(floor, 1, right-b))
    return volume[:, None]


def music_mix(game, tl, path):
    # 音乐只在响度上让出重点，事件与原声的时钟保持一致。
    if sf.info(path).duration + 1/FPS < len(game) / RATE:
        raise ValueError("配乐比成片短，请改用更长的本地配乐和对应节拍文件")
    music = _read(path, 0, len(game))
    rms = np.sqrt(np.mean(music * music))
    if rms < 1e-5:
        raise ValueError("音乐音轨为空")
    music *= .072 / rms
    ranges = [(max(0, e["frame"]-6)*STEP, min(tl["frames"], e["frame"]+9)*STEP)
              for c in tl["clips"] for e in c["events"] if e["kind"] == "kill"]
    music *= duck(len(game), ranges, .52, 5*STEP, 15*STEP)
    fade = min(len(game)//3, RATE)
    music[:STEP*3] *= np.linspace(0, 1, min(len(game), STEP*3))[:, None]
    music[-fade:] *= np.linspace(1, 0, fade)[:, None]
    return game * .85 + music


def narrated_mix(game, speech, cues):
    gain = duck(len(game), [(v["start"]*STEP, v["end"]*STEP) for v in cues], .43, 5*STEP, 12*STEP)
    return game * gain + speech[:, None]


def meter(path):
    run = subprocess.run([FFMPEG, "-hide_banner", "-nostdin", "-nostats", "-i", str(path),
                          "-vn", "-af", "ebur128=peak=true:framelog=verbose", "-f", "null", "-"],
                         check=True, capture_output=True)
    summary = run.stderr.decode("utf-8", errors="replace").split("Summary:")[-1]
    def read(label):
        result = re.search(label + r":\s*(-?[\d.]+)", summary)
        if not result:
            raise ValueError(f"无法检测响度 {path}")
        return float(result.group(1))
    return dict(lufs=read(r"\bI"), lra=read("LRA"), dbtp=read("Peak"))


def encode_audio(mix, work: Path, name):
    wav = work / f"{name}.wav"
    aac = work / f"{name}.m4a"
    sf.write(wav, mix, RATE, subtype="FLOAT")
    measured = meter(wav)
    if measured["lufs"] < -42:
        raise ValueError(f"{name} 音量过低")
    gain = min(8.0, -16 - measured["lufs"])
    ceiling = -2.6
    for _ in range(3):
        peak = 10 ** (ceiling / 20)
        filters = (f"volume={gain:.2f}dB,aresample=192000,"
                   f"alimiter=limit={peak:.6f}:level=0:attack=5:release=80:latency=1,"
                   f"aresample={RATE},apad,atrim=end_sample={len(mix)}")
        subprocess.run([FFMPEG, "-nostdin", "-v", "error", "-y", "-i", str(wav),
                        "-af", filters, "-c:a", "aac", "-b:a", "256k", str(aac)], check=True)
        out = meter(aac)
        if out["dbtp"] <= -1.1 and -18 <= out["lufs"] <= -14:
            return aac
        if out["dbtp"] > -1.1:
            ceiling -= out["dbtp"] + 1.8
        gain += min(3, -16 - out["lufs"])
    raise ValueError(f"{name} 音频未通过编码后复测 {out}")
