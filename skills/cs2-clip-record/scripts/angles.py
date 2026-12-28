"""同一回放时刻的原录机位对照。用每路独立的校准偏移寻帧，输出对照帧与时间记录。"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import sys

import cv2 as cv
import numpy as np


def sample_points(cut, n, frames):
    if frames is not None:
        if (not frames or len(frames) > 16 or len(set(frames)) != len(frames)
                or any(not cut.start <= t < cut.stop for t in frames)):
            raise ValueError("抽帧需在同一指定镜头之内，最多 16 个不同的帧号")
        return sorted(frames)
    if not 1 <= n <= 16:
        raise ValueError("一次抽取 1 到 16 帧")
    return sorted(set(cut.start+min(cut.duration-1, math.floor((k+.5)*cut.duration/n))
                      for k in range(n)))


def times_at(src, ticks):
    seconds = src.seconds(ticks)
    ids = seconds*src.fps
    if np.any(ids < -1e-5) or np.any(ids > src.count-1+1e-5):
        raise ValueError(f"机位 {src.name} 没有覆盖全部所选时刻")
    return [dict(source_frame=int(round(index)), seconds=round(float(t), 7),
                 sample_delta_ms=round(float(1000*(round(index)/src.fps-t)), 4))
            for t, index in zip(seconds, ids)]


def extract(edit, number, folder, count, frames=None, alt=None, width=640, depth=False):
    from render import Reader
    from timeline import Source
    if not 1 <= number <= len(edit.cuts):
        raise ValueError("镜头从 1 开始编号")
    cut = edit.cuts[number-1]
    media = edit.base/edit.data["takes"]
    opt = edit.data["sources"]
    primary = Source.load(media/cut.src, opt[cut.src])
    cut.check(primary)
    alt = alt or cut.data.get("sound")
    sources = [primary]
    if alt is not None and alt != cut.src:
        if alt not in opt:
            raise ValueError("对照机位必须是该工程现有的来源")
        target = Source.load(media/alt, opt[alt])
        sha = primary.meta.get("demo_sha256")
        if not sha or sha != target.meta.get("demo_sha256"):
            raise ValueError("两个机位来自不同对局或缺少回放散列")
        sources.append(target)
    if depth and not primary.depth:
        raise ValueError("该主机位没有真实深度流")
    positions = sample_points(cut, count, frames)
    ticks = np.array([float(cut.curve(f)) for f in positions])
    table = [dict(frame=f, tick=round(float(t), 6), samples={}) for f, t in zip(positions, ticks)]
    for s in sources:
        for row, entry in zip(table, times_at(s, ticks)):
            row["samples"][s.name] = entry
    folder.mkdir(parents=True, exist_ok=False)
    cols = []
    keys = []
    flags = []
    for src in sources:
        if any(ticks[0] < key[0][0] <= ticks[-1] for key in src.meta.get("cameras", [])[1:]):
            flags.append(f"{src.name} 含机位切换，不能直接替换整镜")
        keys.append(src.name)
        reader = Reader(src.movie, src.fps, width, False)
        try:
            cols.append([reader.get(row["samples"][src.name]["source_frame"]).copy() for row in table])
        finally:
            reader.close()
    if depth:
        reader = Reader(primary.depth, primary.fps, width, True)
        try:
            keys.append("DEPTH")
            tiles = []
            for row in table:
                mono = reader.get(row["samples"][primary.name]["source_frame"])
                tiles.append(cv.cvtColor(mono, cv.COLOR_GRAY2BGR))
                h, w = mono.shape[:2]
                row["center_depth_code_median"] = float(np.median(mono[2*h//5:3*h//5, 2*w//5:3*w//5]))
            cols.append(tiles)
        finally:
            reader.close()
    tiles = []
    for i, record in enumerate(table):
        strip = []
        for j, key in enumerate(keys):
            banner = np.full((26, width, 3), 22, dtype=np.uint8)
            cv.putText(banner, f"{key}   F{record['frame']}   tick {record['tick']:.2f}",
                       (8, 18), cv.FONT_HERSHEY_SIMPLEX, .48, (220, 224, 233), 1, cv.LINE_AA)
            strip.append(np.vstack((banner, cols[j][i])))
        tiles.append(np.hstack(strip))
    ok, encoded = cv.imencode(".jpg", np.vstack(tiles), [cv.IMWRITE_JPEG_QUALITY, 95])
    if not ok:
        raise ValueError("无法编码对照图")
    with (folder/"angles.jpg").open("xb") as f:
        f.write(encoded.tobytes())
    report = dict(shot=number, columns=keys, observations=table, warnings=flags,
                  calibration=[dict(id=s.name, fps=s.fps, offset_s=s.offset) for s in sources])
    with (folder/"angles.json").open("x", encoding="utf8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("edit", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--engine", type=Path, required=True)
    p.add_argument("--shot", type=int, required=True)
    p.add_argument("--alt", help="指定同场机位。默认取该镜头的声源机位")
    p.add_argument("--width", type=int, choices=[480, 640, 960], default=640)
    p.add_argument("--depth", action="store_true")
    choice = p.add_mutually_exclusive_group()
    choice.add_argument("--count", type=int, default=3)
    choice.add_argument("--frames", type=int, nargs="+")
    a = p.parse_args()
    for name in ("timeline.py", "render.py"):
        (a.engine/name).resolve(strict=True)
    sys.path.insert(0, str(a.engine.resolve()))
    from timeline import Edit
    report = extract(Edit(a.edit, sources=False), a.shot, a.output, a.count,
                     a.frames, a.alt, a.width, a.depth)
    print(report["columns"], len(report["observations"]), "帧", report["warnings"])


if __name__ == "__main__":
    main()
