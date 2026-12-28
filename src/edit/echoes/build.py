"""从拍摄素材、音乐原件和剪辑表重建一版影片，同时保留混音与校验记录。"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import time

if __package__:
    from . import render, sound, verify
    from .timeline import Edit
else:
    import render
    import sound
    import verify
    from timeline import Edit


def build(script, movie, work, width=1920, crf=14, audio_only=False):
    if movie.exists() and not audio_only:
        raise FileExistsError(f"请指定新的成片文件名 {movie}")
    if movie.suffix.lower() != ".mp4":
        raise ValueError("目标文件需要 .mp4 后缀")
    if not 0 <= crf <= 35 or width not in (640,960,1280,1920):
        raise ValueError("编码参数超出支持范围")
    for name in ["ffmpeg", "ffprobe"]:
        if not shutil.which(name):
            raise FileNotFoundError(f"PATH 中找不到 {name}")
    start = time.monotonic()
    print("校验剪辑表及原录", flush=True)
    edit = Edit(script)
    digest = hashlib.sha256(script.read_bytes()).hexdigest()[:12]
    session = work / (movie.stem+"-"+digest)
    session.mkdir(exist_ok=True, parents=True)
    edit.log(session)
    print("镜头", len(edit.cuts), "事件", len(edit.events), "帧", edit.frames, flush=True)
    sound.mix(edit, session)
    mix = session/"mix.wav"
    print("混音", mix, flush=True)
    if audio_only:
        return
    files = render.render(edit, work/"shots", width, crf)
    render.mux(files, mix, movie, edit.data)
    print("成片复检", movie, flush=True)
    stats = verify.inspect(edit, movie, mix)
    stats["render_seconds"] = round(time.monotonic() - start, 1)
    with movie.open("rb") as f:
        stats["sha256"] = hashlib.file_digest(f, "sha256").hexdigest()
    report = session/"verify.json"
    report.write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf8")
    print("检查结果", report, flush=True)
    print(json.dumps({k:v for k,v in stats.items() if k!="mux"}, ensure_ascii=False), flush=True)
    if not stats["passed"]:
        raise RuntimeError("校验未通过，保留成片与检查结果供复查")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("script", type=Path)
    ap.add_argument("movie", type=Path)
    ap.add_argument("--work", type=Path, help="镜头缓存及混音目录，默认位于成片旁边")
    ap.add_argument("--width", type=int, choices=[640, 960, 1280, 1920], default=1920)
    ap.add_argument("--crf", type=int, default=14)
    ap.add_argument("--audio-only", action="store_true", help="只输出混音，用于调节现场声")
    args = ap.parse_args()
    build(args.script.resolve(), args.movie.resolve(),
          args.work or args.movie.resolve().parent/"work", args.width, args.crf, args.audio_only)


if __name__ == "__main__":
    main()
