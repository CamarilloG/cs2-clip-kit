"""只改变指定范围内的配乐或现场声。保留原混音其余采样，按需复制原视频流重新封装。"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import subprocess
import sys

import numpy as np
from scipy.io import wavfile

FPS, SR = 60, 48_000


def region(doc, chapter=None, frames=None):
    n = doc["frames"]
    if chapter is not None:
        edges = [x["frame"] for x in doc.get("chapters", [])] + [n]
        if (not 1 <= chapter < len(edges) or edges[0] != 0
                or any(a >= b for a, b in zip(edges, edges[1:]))):
            raise ValueError("无效章节")
        frames = edges[chapter-1:chapter+1]
    a, b = frames or (0, n)
    if not all(type(x) is int for x in (a, b, n)) or not 0 <= a < b <= n:
        raise ValueError("无效的帧区间")
    return a*(SR//FPS), b*(SR//FPS)


def level(master, x, y, original, trim, span, music_db, game_db, ramp_ms, game_only=False):
    if not all(math.isfinite(g) and -60 <= g <= 12 for g in (music_db, game_db)):
        raise ValueError("分轨增益应在 -60 至 12 dB 之间")
    if not -24 <= trim <= 0 or not .1 <= ramp_ms <= 500:
        raise ValueError("混音总线或淡化参数无效")
    gain = 10.**(trim/20.)
    clean = master(x, y)*gain
    if not np.array_equal(original, clean.astype("<f4")):
        raise ValueError("分轨、总线参数或引擎版本与原混音不符，先核对来源")
    del clean
    lo, hi = span
    if not 0 <= lo < hi <= len(original) or hi-lo < 2:
        raise ValueError("修改范围超出原版")
    if game_only:
        if music_db or game_db or lo or hi != len(original):
            raise ValueError("仅比赛声按完整工程的原始分轨导出，不能同时改增益或限定范围")
        if not np.isfinite(y).all() or np.max(np.abs(y)) >= 1.:
            raise ValueError("比赛声分轨需要先检查电平")
        x.fill(0)
        return y.copy()
    n = min(round(SR*ramp_ms/1000), (hi-lo)//2)
    w = np.ones((hi-lo, 1), dtype="f")
    w[:n, 0] = np.sin(np.linspace(0, np.pi/2, n))**2
    w[-n:, 0] = w[:n, 0][::-1]
    for raw, delta in ((x, music_db), (y, game_db)):
        raw[lo:hi] *= 1. + (10.**(delta/20.)-1.)*w
    changed = master(x, y)*gain
    result = original.copy()
    # 保留边界外的原始采样。交叉淡化控制前视限幅器在段落接缝的影响。
    result[lo:hi] += (changed[lo:hi]-original[lo:hi])*w
    if not np.isfinite(result).all() or np.max(np.abs(result)) >= 1.:
        raise ValueError("混音结果无效")
    return result


def read_stems(folder, count):
    stems = []
    for k in ("music", "game", "mix"):
        sr, data = wavfile.read(folder/(k+".wav"))
        if (sr != SR or data.dtype != np.float32 or data.shape != (count, 2)
                or not np.isfinite(data).all()):
            raise ValueError(f"{k}.wav 需要与剪辑表等长的 48 kHz 双声道浮点分轨")
        stems.append(data)
    return stems


def video_digest(path):
    return subprocess.check_output([
        "ffmpeg", "-v", "error", "-nostdin", "-xerror", "-i", str(path),
        "-map", "0:v:0", "-c", "copy", "-f", "hash", "-hash", "sha256", "-"
    ], text=True).split("=")[-1].strip()


def remux(movie, wav, target, doc, reference):
    from fractions import Fraction
    from timeline import probe, Edit
    from verify import audio_stats, chapter_stats, compare_audio
    edit = Edit(reference, sources=False)
    for path in (movie, target):
        if path == target:
            subprocess.run([
                "ffmpeg", "-nostdin", "-v", "error", "-xerror", "-n", "-i", str(movie),
                "-i", str(wav), "-map", "0:v:0", "-map", "1:a:0", "-map_chapters", "0",
                "-map_metadata", "0", "-c:v", "copy", "-c:a", "aac", "-b:a", "320k",
                "-movflags", "+faststart", "-video_track_timescale", "60000",
                "-movie_timescale", "60000", str(target)], check=True)
        info = probe(path)
        video = info["video"]
        if (int(video["nb_frames"]) != doc["frames"] or Fraction(video["avg_frame_rate"]) != FPS
                or abs(float(video["start_time"])) > .001 or
                chapter_stats(path, edit)["max_time_error_ms"] > 1):
            raise ValueError("视频与剪辑表的帧率、帧数或章节不匹配")
    digest = video_digest(movie)
    if digest != video_digest(target):
        raise ValueError("视频流发生了变化")
    stats = audio_stats(target)
    duration = doc["frames"]/FPS
    a = info["audio"]
    if (abs(float(a["duration"])-duration) > .001 or abs(float(a["start_time"])) > .001
            or int(a["channels"]) != 2 or int(a["sample_rate"]) != SR or stats["dbtp"] >= -.1):
        raise ValueError("请检查重封装时长、音量与声道")
    verified = compare_audio(wav, target, duration)
    if verified["max_delay_samples"] > 2 or verified["min_corr"] < .95:
        raise ValueError("成片音轨与混音不符")
    return dict(video_sha256=digest, audio=stats, mux=verified)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("edit", type=Path)
    p.add_argument("stems", type=Path, help="同一版 music.wav、game.wav、mix.wav 所在目录")
    p.add_argument("output", type=Path)
    p.add_argument("--engine", type=Path, required=True)
    p.add_argument("--music-db", type=float, default=0.)
    p.add_argument("--game-only", action="store_true", help="整段直接保留原比赛声分轨，不混入音乐")
    p.add_argument("--game-db", type=float, default=0.)
    p.add_argument("--ramp-ms", type=float, default=45.)
    p.add_argument("--movie", type=Path, help="同一版视频，选填。提供时另输出 remix.mp4")
    where = p.add_mutually_exclusive_group()
    where.add_argument("--chapter", type=int)
    where.add_argument("--frames", type=int, nargs=2)
    args = p.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    (args.engine/"sound.py").resolve(strict=True)
    sys.path.insert(0, str(args.engine.resolve()))
    from sound import master
    doc = json.loads(args.edit.read_bytes())
    span = region(doc, args.chapter, args.frames)
    music, game, original = read_stems(args.stems, doc["frames"]*(SR//FPS))
    mixed = level(master, music, game, original, doc.get("trim_db", 0.), span,
                  args.music_db, args.game_db, args.ramp_ms, game_only=args.game_only)
    lo, hi = span
    report = dict(start_frame=lo//(SR//FPS), stop_frame=hi//(SR//FPS),
                  game_only=args.game_only, music_db=None if args.game_only else args.music_db,
                  game_db=args.game_db, ramp_ms=0 if args.game_only else args.ramp_ms,
                  changed_samples=int(np.count_nonzero(np.any(mixed != original, axis=1))),
                  outside_unchanged=(np.array_equal(mixed[:lo], original[:lo]) and
                                     np.array_equal(mixed[hi:], original[hi:])))
    args.output.mkdir(exist_ok=False, parents=True)
    for name, audio in (("music", music), ("game", game), ("mix", mixed)):
        wavfile.write(args.output/(name+".wav"), SR, audio.astype("<f4", copy=False))
    if args.movie:
        report.update(remux(args.movie.resolve(strict=True), args.output/"mix.wav",
                            args.output/"remix.mp4", doc, args.edit))
    with (args.output/"remix.json").open("x", encoding="utf8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(json.dumps({k: v for k, v in report.items() if k != "mux"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
