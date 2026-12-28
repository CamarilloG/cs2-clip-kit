"""检查成片时间码、音画时长、镜头断点和混音封装，另列出需要回看的长暗场或静帧。"""
from __future__ import annotations

import argparse
from fractions import Fraction
import json
from pathlib import Path
import re
import subprocess

import av
import cv2 as cv
import numpy as np
from scipy.signal import correlate

if __package__:
    from .timeline import Edit, FPS, SR, decode_audio, probe
else:
    from timeline import Edit, FPS, SR, decode_audio, probe


def spans(mask, length):
    """以半开区间列出连续的 True。"""
    edges = np.diff(np.r_[0, np.asarray(mask, dtype=np.int8), 0])
    return [[int(a), int(b)] for a, b in zip(np.flatnonzero(edges == 1), np.flatnonzero(edges == -1))
            if b-a >= length]


def video_stats(path, edit):
    cv.setNumThreads(1)
    start = {c.start for c in edit.cuts}
    pts, levels, motion, edges = [], [], [], []
    prev = None
    with av.open(str(path)) as source:
        stream = source.streams.video[0]
        stream.codec_context.thread_count = 3
        width, height = stream.width, stream.height
        if width*9 != height*16 or width % 2:
            raise ValueError("成片宽高比例不符")
        pad = (height - 2*round(width*424/1920))//2
        for i, frame in enumerate(source.decode(video=0)):
            if frame.is_corrupt or frame.pts is None:
                raise ValueError(f"视频帧损坏或缺少时间戳 {i}")
            t = float(frame.pts*frame.time_base)
            pts.append(t-i/FPS)
            p = frame.planes[0]
            if frame.format.name != "yuv420p":
                raise ValueError("成片需为兼容性较好的 yuv420p")
            y = np.ndarray((height, width), np.uint8, buffer=p, strides=(p.line_size, 1))
            sample = y[pad+2:height-pad-2:4, ::4]
            levels.append(cv.mean(sample)[0])
            edges.append(max(cv.mean(y[2:pad-4:4, ::4])[0], cv.mean(y[height-pad+4:-2:4, ::4])[0]))
            motion.append(255. if i in start else cv.mean(cv.absdiff(sample, prev))[0])
            prev = sample.copy()
    if len(pts) != edit.frames:
        raise ValueError(f"解码帧数错误 {len(pts)} / {edit.frames}")
    peak_error = float(np.max(np.abs(pts))*1000)
    return dict(width=width, height=height, frames=len(levels), max_pts_error_ms=round(peak_error, 5),
                bar_max=round(float(max(edges)), 2), dark=spans(np.array(levels)<21, 4),
                bright=spans(np.array(levels)>215, 3), freeze=spans(np.array(motion)<.12, 9),
                luma_percentiles=np.round(np.percentile(levels, [1, 10, 50, 90, 99]), 1).tolist())


def audio_stats(path):
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-nostats", "-i", str(path),
           "-vn", "-af", "ebur128=peak=true:framelog=verbose", "-f", "null", "-"]
    out = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True)
    part = out.stderr.decode("utf8", errors="replace").split("Summary:")[-1]
    fields = {}
    for k, a in (("lufs", "I"), ("range_lu", "LRA"), ("dbtp", "Peak")):
        val = re.search(r"\b" + a + r":\s+(-?\d+(?:\.\d+)?)\s", part)
        if not val:
            raise RuntimeError(f"响度读数不完整 {part[-500:]}")
        fields[k] = float(val.group(1))
    return fields


def correlation(a, b):
    """同一时间窗内比较 PCM 与交付音轨，返回解码延迟样本与互相关系数。"""
    a = a - a.mean()
    b = b - b.mean()
    power = float(np.linalg.norm(a))*float(np.linalg.norm(b))
    if power < 1e-7:
        return None
    x = correlate(b, a, mode="full", method="fft")
    best = int(np.argmax(x))
    return [best-len(a)+1, round(float(x[best]/power), 6)]


def compare_audio(mix, path, duration):
    locations = np.linspace(.08, max(duration-2.1, .08), max(3, round(duration/8)))
    ref = decode_audio(mix).mean(axis=1)
    final = decode_audio(path).mean(axis=1)
    checks = []
    for t in locations:
        i = round(t*SR)
        end = min(i+2*SR, len(final), len(ref))
        data = correlation(ref[i:end], final[i:end])
        if data:
            checks.append([round(float(t), 2), *data])
    if not checks:
        raise ValueError("比较区间无声")
    return dict(windows=checks, max_delay_samples=max(abs(w[1]) for w in checks),
                min_corr=min(w[2] for w in checks))


def chapter_stats(path, edit):
    """逐一核对章节名称及首尾时间，避免转码丢失或文字乱码。"""
    expected = edit.data.get("chapters", [])
    raw = subprocess.check_output(["ffprobe", "-v", "error", "-of", "json",
                                   "-show_chapters", str(path)])
    chapters = json.loads(raw).get("chapters", [])
    if len(chapters) != len(expected):
        raise ValueError(f"章节数量不一致 {len(chapters)} / {len(expected)}")
    delta = 0.
    for i, (chapter, item) in enumerate(zip(chapters, expected)):
        if chapter.get("tags", {}).get("title") != " ".join(item["title"].split()):
            raise ValueError(f"章节标题不一致 {i+1}")
        stop = expected[i+1]["frame"] if i+1 < len(expected) else edit.frames
        delta = max(delta, abs(float(chapter["start_time"])-item["frame"]/FPS),
                    abs(float(chapter["end_time"])-stop/FPS))
    return dict(count=len(chapters), max_time_error_ms=round(1000*delta, 5))


def inspect(edit, path, mix=None):
    meta = probe(path)
    a, v = meta["audio"], meta["video"]
    valid = (Fraction(v["avg_frame_rate"]) == FPS and int(a["channels"]) == 2
             and int(a["sample_rate"]) == SR and int(v["nb_frames"]) == edit.frames)
    if not valid:
        raise ValueError("视频帧率、声道、采样率或帧数不符")
    d = dict(video=video_stats(path, edit), audio=audio_stats(path), bytes=path.stat().st_size,
             events=len(edit.events), cuts=len(edit.cuts), length=edit.frames/FPS)
    d["chapters"] = chapter_stats(path, edit)
    d["video"].update(codec=v["codec_name"], color_space=v.get("color_space"),
                      transfer=v.get("color_transfer"), primaries=v.get("color_primaries"))
    au = d["audio"]
    au.update(codec=a["codec_name"], channels=int(a["channels"]), sample_rate=int(a["sample_rate"]),
              start_difference_ms=round(1000*(float(a["start_time"])-float(v["start_time"])), 4))
    au["duration_difference_ms"] = round(1000*(float(a["duration"])-edit.frames/FPS), 3)
    d["max_beat_rounding_ms"] = round(1000*max([abs(e["frame"]/FPS-e["time"]) for e in edit.events] or [0]), 3)
    if mix:
        d["mux"] = compare_audio(mix, path, edit.frames/FPS)
    d["passed"] = bool(d["video"]["max_pts_error_ms"] < .1 and d["video"]["bar_max"] < 18.
                       and d["chapters"]["max_time_error_ms"] <= 1.
                       and v["codec_name"] == "h264" and a["codec_name"] == "aac"
                       and all(v.get(k) == "bt709" for k in ("color_space", "color_transfer", "color_primaries"))
                       and abs(au["start_difference_ms"]) <= 1.
                       and abs(au["duration_difference_ms"]) <= 1000/FPS
                       and au["dbtp"] < -.1 and d["max_beat_rounding_ms"] < 500/FPS+.001
                       and (not mix or (d["mux"]["max_delay_samples"] <= 2 and d["mux"]["min_corr"] >= .95)))
    return d


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("script", type=Path)
    ap.add_argument("video", type=Path)
    ap.add_argument("report", type=Path)
    ap.add_argument("--mix", type=Path)
    args = ap.parse_args()
    stats = inspect(Edit(args.script, sources=False), args.video, args.mix)
    args.report.write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(stats, ensure_ascii=False))
    if not stats["passed"]:
        raise SystemExit(1)
