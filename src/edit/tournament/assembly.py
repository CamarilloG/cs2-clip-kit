"""赛事剪辑。合并逐 tick 原录、公开固定视角录像和现场素材，成片单位为 60 fps。"""
from __future__ import annotations

import argparse
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import sys
import time


def digest(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def external(path, item, timeline):
    """固定视角只按文件 PTS 定位，剪辑表用 1/64 秒表示。比赛 tick 单独记录。"""
    file = (path / item["video"]).resolve(strict=True)
    if not item.get("sha256") or digest(file) != item["sha256"]:
        raise ValueError(f"实录校验失败 {file.name}")
    streams = timeline.probe(file)
    v, a = streams["video"], streams["audio"]
    fps = float(Fraction(v["avg_frame_rate"]))
    if (abs(fps-60)>0.12 or (v["width"], v["height"]) != (1920,1080)
            or abs(float(v["duration"])-float(a["duration"])) > .16
            or not 0 <= float(v.get("start_time", "0")) <= .042
            or abs(float(a.get("start_time", "0"))) > .042):
        raise ValueError(f"实录尺寸、帧率或音画时长异常 {file.name}")
    delay = round(fps * float(v["start_time"]))
    return timeline.Source(file.stem, file, None, file, fps, int(v["nb_frames"])+delay,
                           {"start_tick": 0, "source_type": "video", "start_frame": delay}, 0.0)


def open_edit(path, timeline):
    edit = timeline.Edit(path, sources=False)
    for name, item in edit.data["sources"].items():
        if "video" in item:
            src = external(edit.base, item, timeline)
        else:
            src = timeline.Source.load(edit.base / edit.data["takes"] / name, item)
        edit.sources[name] = src
    for cut in edit.cuts:
        src = edit.sources[cut.src]
        cut.check(src)
        if src.seconds(cut.ticks[0])*src.fps < src.meta.get("start_frame", 0)-.0001:
            raise ValueError(f"早于节目首帧 {cut.src}")
        if "sound" in cut.data:
            other = edit.sources[cut.data["sound"]]
            if (not src.meta.get("demo_sha256") or
                    src.meta["demo_sha256"] != other.meta.get("demo_sha256")):
                raise ValueError("跨场音轨")
            if other.seconds(cut.ticks[0]) < 0 or other.seconds(cut.ticks[-1])*other.fps > other.count-1:
                raise ValueError("现场声音轨越界")
    return edit


def build(script, folder, movie, work, width, crf, mode, only=()):
    if not folder.joinpath("timeline.py").exists():
        raise FileNotFoundError("请提供已核验的 echoes 引擎目录")
    sys.path.insert(0, str(folder.resolve()))
    import timeline
    import render
    import verify
    import sound
    import styling
    import checks
    import field

    render._encode_one = field.encode(render)

    verify.video_stats = checks.video_stats
    sound.location_audio = checks.with_beds(sound)
    sound.score = checks.with_gain(sound.score)

    started = time.monotonic()
    if mode == "full" and movie.exists():
        raise FileExistsError(movie)
    edit = open_edit(script, timeline)
    print(movie.stem, len(edit.cuts), "镜头", len(edit.events), "事件", edit.frames, "帧", flush=True)
    if mode == "check":
        return
    session = work / (movie.stem+"-"+digest(script)[:12])
    session.mkdir(parents=True, exist_ok=True)
    edit.log(session)
    if mode in ("audio", "full"):
        sound.mix(edit, session)
        print("混音", session/"mix.wav", flush=True)
    if mode == "audio":
        return
    render.film_frame = styling.make(render.film_frame, render.state)
    for cut in edit.cuts:
        cut.data["style_version"] = digest(Path(styling.__file__))[:16]
        if cut.data.get("full_frame"):
            cut.data["field_version"] = digest(Path(field.__file__))[:16]
    files = render.render(edit, work/"shots", width, crf, only=set(only))
    if mode == "picture":
        (session/"picture.json").write_text(json.dumps([str(x) for x in files], indent=1), encoding="utf8")
        return
    render.mux(files, session/"mix.wav", movie, edit.data)
    result = verify.inspect(edit, movie, session/"mix.wav")
    result["render_seconds"] = round(time.monotonic()-started, 2)
    result["sha256"] = digest(movie)
    (session/"verify.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8")
    print("验收", session/"verify.json", result["passed"], flush=True)
    if not result["passed"]:
        raise RuntimeError("检查未通过，保留输出供复核")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("script", type=Path)
    p.add_argument("movie", type=Path)
    p.add_argument("--engine", type=Path, required=True)
    p.add_argument("--work", type=Path, required=True)
    p.add_argument("--width", type=int, choices=[640,960,1280,1920], default=1920)
    p.add_argument("--crf", type=int, choices=range(36), default=15)
    p.add_argument("--mode", choices=("full","audio","picture","check"), default="full")
    p.add_argument("--only", type=int, nargs="+")
    a = p.parse_args()
    if a.only and a.mode != "picture":
        p.error("局部重渲仅限 --mode picture")
    build(a.script, a.engine, a.movie, a.work, a.width, a.crf, a.mode, a.only or ())
