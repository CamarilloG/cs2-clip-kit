"""从已验收的影片和剪辑表生成本地回看页，无服务器、外部字体或脚本依赖。"""
from __future__ import annotations

import argparse
import html
import json
import os
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import quote

if __package__:
    from .timeline import Edit, FPS
else:
    from timeline import Edit, FPS


def local_url(file, dest):
    file = Path(file).resolve(strict=True)
    try:
        return quote(Path(os.path.relpath(file, dest.parent.resolve())).as_posix())
    except ValueError:  # 媒体位于另一盘符。
        return file.as_uri()


def sections(edit):
    chapters = edit.data.get("chapters") or [dict(frame=0, title=edit.data.get("title", "全片"))]
    result = []
    for j, row in enumerate(chapters):
        start = row["frame"]
        end = chapters[j+1]["frame"] if j+1 < len(chapters) else edit.frames
        if not 0 <= start < end <= edit.frames or (j == 0 and start != 0):
            raise ValueError("章节越界或首章缺失")
        hits = {}
        for e in sorted(edit.events, key=lambda e: e["frame"]):
            if start <= e["frame"] < end:
                p = e["frame"]
                hits[p] = hits.get(p, 0) + 1
        result.append(dict(name=row["title"], start=start, end=end, hits=list(hits.items())))
    return result


def solo(video, tracks, output):
    """把画面和单轨封装进同一容器，由播放器使用同一时钟。原片和分轨均只读。"""
    with tempfile.TemporaryDirectory(prefix=".solo-", dir=output.parent) as folder:
        for key, label in (("music", "仅配乐"), ("game", "仅现场声")):
            target = Path(folder)/(key+".mp4")
            subprocess.run([
                "ffmpeg", "-v", "error", "-nostdin", "-xerror", "-n", "-i", str(video),
                "-i", str(tracks/(key+".wav")), "-map", "0:v:0", "-map", "1:a:0",
                "-map_chapters", "0", "-map_metadata", "0", "-metadata", "title="+label,
                "-c:v", "copy", "-c:a", "aac", "-b:a", "320k", "-movflags", "+faststart",
                "-video_track_timescale", "60000", "-movie_timescale", "60000", str(target)
            ], check=True)
        output.mkdir()
        for item in Path(folder).glob("*.mp4"):
            item.rename(output/item.name)


def make(edit, video, dest, tracks=None, poster=None, small=None):
    title = edit.data.get("title", video.stem)
    media = {"video": local_url(video, dest)}
    if tracks:
        for key in ("music", "game"):
            media[key] = local_url(tracks/(key+".mp4"), dest)
    if poster:
        media["cover"] = local_url(poster, dest)
    if small:
        media["small"] = local_url(small, dest)
    data = dict(media=media, fps=FPS, frames=edit.frames, count=len(edit.events), chapters=sections(edit))
    # 只把回看所需的显示名及时间码写进页面。回放地址、原始音乐地址及 ID 不进入页面。
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    template = Path(__file__).with_name("player.html").read_text(encoding="utf8")
    page = template.replace("__EDL__", payload, 1).replace("__TITLE__", html.escape(title))
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("x", encoding="utf-8") as f:
        f.write(page)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("script", type=Path)
    ap.add_argument("movie", type=Path)
    ap.add_argument("output", type=Path)
    ap.add_argument("--tracks", type=Path, help="含 music.mp4 和 game.mp4 的试听目录")
    ap.add_argument("--prepare", type=Path, help="把此目录中的两个 WAV 与画面封装到新的 --tracks 目录")
    ap.add_argument("--poster", type=Path)
    ap.add_argument("--small", type=Path, help="可选的同长度轻量版")
    args = ap.parse_args()
    edit = Edit(args.script, sources=False)
    if args.output.exists():
        raise FileExistsError(args.output)
    if args.prepare:
        if not args.tracks or args.tracks.exists():
            ap.error("--prepare 需要用 --tracks 指定新的试听目录")
        args.tracks.parent.mkdir(parents=True, exist_ok=True)
        solo(args.movie, args.prepare, args.tracks)
    make(edit, args.movie, args.output, args.tracks, args.poster, args.small)


if __name__ == "__main__":
    main()
