"""从已经审核的第一人称直接出片。共用横屏视频流，竖屏保留人物和动作中心。"""
from __future__ import annotations

import json
import math
from pathlib import Path
import subprocess
import tempfile

from highlight_qc import FFMPEG, probe
from highlight_timeline import FPS
from highlight_overlay import overlay
import highlight_audio as audio

STYLES = ("original", "cool-film", "vivid")
FILES = {"original": "原声版", "beat": "重点卡点版", "vertical": "竖屏原声版"}


def _grade(style, work):
    if style == "original":
        return ""
    if style not in STYLES:
        raise ValueError(f"首遍不支持此预设 {style}")
    import numpy as np
    from color_lut import build_3d_lut
    colors = build_3d_lut(style)
    np.savetxt(work / "grade.cube", colors.reshape(-1, 3), fmt="%.6f",
               header=f"LUT_3D_SIZE {len(colors)}", comments="")
    return "lut3d=file=grade.cube,format=yuv420p,"


def portrait(i, crop):
    x = math.floor(1920 * crop["x"] / 2) * 2
    right = math.ceil(1920 * (crop["x"] + crop["width"]) / 2) * 2
    width = min(1920, right) - x
    height = round(1080 * 1080 / width / 2) * 2
    return (f"split=2[bg{i}][fg{i}];"
            f"[bg{i}]crop=608:1080,scale=108:192,boxblur=10:2,eq=brightness=-0.22:saturation=0.55,"
            f"scale=1080:1920,setsar=1[back{i}];"
            f"[fg{i}]crop={width}:1080:{x}:0,scale=1080:{height}:flags=lanczos,setsar=1[sharp{i}];"
            f"[back{i}][sharp{i}]overlay=x=0:y=(H-h)/2:shortest=1,")


def video(tl, takes, work, name="master", *, style="original", vertical=False, cues=()):
    overlay(tl, work / f"{name}.ass", vertical=vertical, cues=cues)
    cmd = [FFMPEG, "-nostdin", "-v", "error", "-xerror", "-filter_complex_threads", "3"]
    filters = []
    for i, c in enumerate(tl["clips"]):
        count = c["end"] - c["start"]
        # seek 交给解码器精确定位。裁到指定帧数后再拼接，避免逐段浮点舍入。
        cmd += ["-threads", "1", "-ss", f'{c["src"] / FPS:.8f}', "-t", f"{(count+1)/FPS:.8f}",
                "-i", str(Path(takes[c["key"]]["beauty"]).resolve())]
        filters.append(f"[{i}:v]trim=end_frame={count},setpts=PTS-STARTPTS,"
                       + (portrait(i, c["crop"]) if vertical else "")
                       + f"setsar=1,format=yuv420p[v{i}]")
    n = len(tl["clips"])
    filters.append("".join(f"[v{i}]" for i in range(n)) +
                   f"concat=n={n}:v=1:a=0,settb=1/{FPS},setpts=N,"
                   + _grade(style, work) + f"ass={name}.ass[out]")
    (work / "graph.txt").write_text(";\n".join(filters), encoding="utf-8")
    filename = work / f"{name}.mp4"
    subprocess.run(cmd + ["-/filter_complex", "graph.txt", "-map", "[out]", "-an", "-r", str(FPS),
                          "-c:v", "libx264", "-crf", "16", "-threads", "6", "-preset", "veryfast",
                          "-g", "120", "-pix_fmt", "yuv420p", str(filename)], cwd=work, check=True)
    if int(probe(filename)["video"]["nb_frames"]) != tl["frames"]:
        raise ValueError(f"{name} 画面总帧数与时间线不符")
    return filename


def mux(tl, base, sound, dest, vertical=False):
    subprocess.run([FFMPEG, "-nostdin", "-v", "error", "-n", "-i", str(base), "-i", str(sound),
                    "-map", "0:v:0", "-map", "1:a:0", "-c", "copy", "-movflags", "+faststart",
                    str(dest)], check=True)
    info = probe(dest)
    v = info["video"]
    if ((v["width"], v["height"]) != ((1080, 1920) if vertical else (1920, 1080))
            or int(v["nb_frames"]) != tl["frames"] or v["r_frame_rate"] != f"{FPS}/1"
            or abs(float(info["audio"]["duration"]) - tl["frames"] / FPS) > .025):
        raise ValueError(f"{dest.name} 帧数、尺寸或音画时长不符")
    meter = audio.meter(dest)
    if meter["dbtp"] > -1 or not -18 <= meter["lufs"] <= -14:
        raise ValueError(f"{dest.name} 电平异常 {meter}")
    return dict(file=dest.name, frames=int(v["nb_frames"]), width=v["width"], height=v["height"],
                **meter)


def produce(tl, takes, destination, *, versions=("original",), bgm=None, style="original"):
    if not versions or set(versions) - FILES.keys() or len(set(versions)) != len(versions):
        raise ValueError("输出版本为空、未知或重复")
    folder = Path(destination).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    if any(folder.iterdir()):
        raise FileExistsError(f"成片目录非空，保留已有内容 {folder}")
    report = dict(style=style, videos={})
    with tempfile.TemporaryDirectory(dir=folder, prefix="encode-") as tmp:
        work = Path(tmp)
        game = audio.game_track(tl, takes)
        picture, sound = {}, {}
        for version in versions:
            print(f"生成 {FILES[version]}", flush=True)
            aud = "original" if version == "vertical" else version
            vid = "master" if version in ("original", "beat") else version
            if aud not in sound:
                if aud == "beat":
                    if not bgm:
                        raise ValueError("生成重点卡点版需要通过 --bgm 指定配乐文件")
                    mix = audio.music_mix(game, tl, bgm)
                else:
                    mix = game
                sound[aud] = audio.encode_audio(mix, work, aud)
            if vid not in picture:
                picture[vid] = video(tl, takes, work, vid, style=style, vertical=vid == "vertical")
            dest = work / (FILES[version] + ".mp4")
            report["videos"][version] = mux(tl, picture[vid], sound[aud], dest, vid == "vertical")
            print(report["videos"][version], flush=True)
        for v in report["videos"].values():
            (work / v["file"]).rename(folder / v["file"])
    (folder / "timeline.json").write_text(json.dumps(tl, ensure_ascii=False, indent=2), encoding="utf8")
    (folder / "manifest.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")
    return report
