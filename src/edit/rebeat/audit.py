"""对齐到成片的游戏声与配乐，逐事件记录实际响度差和最近瞬态。"""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

import numpy as np
from scipy.io import wavfile
from scipy.ndimage import gaussian_filter1d

from .mixer import MS, SR, level, rms_ms, stereo


def _rms(x):
    return float(level(np.sqrt(np.mean(x * x, dtype=np.float64))))


def edge_offset(block):
    """分析前后各 100 毫秒。返回局部最强上升沿相对中心的偏移量，单位为毫秒。"""
    if len(block) != 200 * MS:
        raise ValueError("预期 200 毫秒立体声")
    hi = np.diff(block, axis=0, prepend=np.zeros((1, 2), dtype=block.dtype))
    env = gaussian_filter1d(rms_ms(block), 1.0) + 0.85 * gaussian_filter1d(
        rms_ms(hi), 1.0
    )
    delta = np.maximum(env - np.roll(env, 4), 0)
    if np.max(delta[45:145]) < 1e-7:
        return None
    return int(np.argmax(delta[45:145])) - 55


def events(game, music, rows, fps=60):
    """返回每条击杀的配乐、实录 RMS 与目标时间差。同帧双杀保留两条。"""
    if not isinstance(fps, int) or fps <= 0 or SR % fps or game.shape != music.shape:
        raise ValueError("要求可整除采样率的帧率和等长的音轨")
    stereo(game)
    stereo(music)
    samples = SR // fps
    records = []
    last = -1
    for i, r in enumerate(rows):
        frame = r["frame"]
        target = float(r["time"])
        if (
            type(frame) is not int
            or frame < 0
            or frame < last
            or not np.isfinite(target)
        ):
            raise ValueError(f"事件顺序或时间异常 {i}")
        last = frame
        index = frame * samples
        if index >= len(game) or abs(frame - target * fps) > 0.50001:
            raise ValueError(f"击杀未对齐到最近一帧 {i}")
        window = slice(max(0, index - 50 * MS), min(len(game), index + 100 * MS))
        block = game[max(0, index - 100 * MS) : index + 100 * MS]
        edge = edge_offset(block) if len(block) == 200 * MS else None
        foreground = _rms(game[window])
        background = _rms(music[window])
        records.append(
            {
                "event": i,
                "frame": frame,
                "sample": index,
                "offset_ms": round(1000 * (frame / fps - target), 5),
                "rise_ms": edge,
                "game_dbfs": round(foreground, 3),
                "music_dbfs": round(background, 3),
                "gap_db": round(foreground - background, 3),
            }
        )
    return records


def load(path):
    sr, x = wavfile.read(path, mmap=True)
    if sr != SR or x.dtype.kind != "f":
        raise ValueError("请使用 48 kHz 浮点 WAV 分轨")
    return x


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("edit", "game", "music", "report"):
        parser.add_argument(key, type=Path)
    opt = parser.parse_args()
    edit = json.loads(opt.edit.read_bytes())
    records = events(
        load(opt.game), load(opt.music), edit["events"], edit.get("fps", 60)
    )
    if not records:
        raise ValueError("剪辑表没有事件")
    with opt.report.open("x", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(records[0].keys()))
        writer.writeheader()
        writer.writerows(records)
    print(f"事件 {len(records)}，独立落点 {len({r['frame'] for r in records})}")


if __name__ == "__main__":
    main()
