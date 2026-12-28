"""从已有成片和剪辑表生成可按玩家或事件浏览、逐项另存的本地回看页。"""
from __future__ import annotations

import argparse
import base64
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

HERE = Path(__file__).resolve().parent
if __name__ == "__main__":
    sys.path.insert(0, str(HERE))
from segment import FPS, check, extract, interval


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def outline(doc, before=1., after=1.5, chapter=None):
    """保留原片位置编号。无事件的片头、桥段不放进事件选择器。"""
    chapters = doc.get("chapters") or [{"title": doc.get("title", "全片"), "frame": 0}]
    if chapter is not None and not 1 <= chapter <= len(chapters):
        raise ValueError("章节编号超出范围")
    by_frame = defaultdict(list)
    for row in doc["events"]:
        by_frame[row["frame"]].append(row)
    packs = {}
    clips = {}
    for number, (frame, rows) in enumerate(sorted(by_frame.items()), 1):
        part = interval(doc, event=number, before=before, after=after)
        window = part["event_window"]
        ch = window["chapter"]
        if chapter is not None and ch != chapter:
            continue
        if len({(r["src"], r["tick"], r["player"]) for r in rows}) != 1:
            raise ValueError(f"第 {frame} 帧含不同来源、时刻或主角，先复核时间线")
        target = f"p{number:03d}"
        group = f"ch{ch:03d}"
        if ch not in packs:
            full = interval(doc, chapter=ch)
            clips[group] = full
            packs[ch] = dict(id=group, number=ch, title=chapters[ch-1]["title"],
                             start=full["start"], stop=full["stop"], points=[])
        clips[target] = part
        packs[ch]["points"].append(dict(
            id=target, position=number, frame=frame, player=rows[0]["player"].strip(),
            others=[r["other"] for r in rows], count=len(rows),
            start=part["start"], stop=part["stop"], kills=part["kills"],
            padding=window["actual_frames"], limited=window["limited_by"]))
    if not packs:
        raise ValueError("选定范围内没有可定位的事件")
    return dict(fps=FPS, title=doc.get("title", "高光"), groups=list(packs.values())), clips


def record(out, movie, count, item, width, name, pos):
    folder = out/"片段"/name
    file = folder/"clip.mp4"
    details = extract(movie, count, item, folder, width)
    digest = sha(file)
    # 双击 HTML 时 file 协议下部分浏览器会用新页面打开同目录视频。
    # 按需读取一个本机片段并生成 Blob，下载与播放始终使用同一份字节。
    with (out/"媒体"/(name+".js")).open("xb") as f:
        f.write(b'window.receiveClip("'+name.encode("ascii")+b'","')
        f.write(base64.b64encode(file.read_bytes()))
        f.write(b'");\n')
    cover = out/"媒体"/(name+".jpg")
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-n",
                    "-ss", f"{max(0, min(pos, item['frames']-1))/FPS:.7f}",
                    "-threads", "2", "-i", str(file), "-frames:v", "1",
                    "-filter_threads", "1", "-vf", "scale='min(960,iw)':-2",
                    "-q:v", "3", str(cover)], check=True)
    if not cover.stat().st_size:
        raise ValueError("缺少封面")
    print(name, details["frames"], "帧", flush=True)
    return dict(name=name, frames=details["frames"], width=details["size"][0],
                bytes=file.stat().st_size, sha256=digest)


def prepare(edit, movie, out, *, width=960, before=1., after=1.5, chapter=None, jobs=2):
    if out.exists():
        raise FileExistsError("输出目录已存在，请另选新目录")
    doc = json.loads(edit.read_bytes())
    book, clips = outline(doc, before, after, chapter)
    w, h = check(movie, doc["frames"])
    if width and (width > w or w*9 != h*16):
        raise ValueError("不自动放大视频或改变宽高比")
    first = {}
    for group in book["groups"]:
        first[group["id"]] = group["points"][0]["frame"]-group["start"]
        for point in group["points"]:
            first[point["id"]] = point["frame"]-point["start"]
    book.update(source_frames=doc["frames"], edit_sha256=sha(edit), source_sha256=sha(movie))
    out.mkdir(parents=True, exist_ok=False)
    (out/"媒体").mkdir()
    (out/"片段").mkdir()
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        futures = [pool.submit(record, out, movie, doc["frames"], task, width, name, first[name])
                   for name, task in clips.items()]
        try:
            records = [future.result() for future in futures]
        except BaseException:
            for f in futures:
                f.cancel()
            raise
    book["files"] = {r["name"]: r for r in records}
    with (out/"moments.json").open("x", encoding="utf8") as f:
        json.dump(book, f, indent=2, ensure_ascii=False)
    return book


def validate(out, book):
    expected = {}
    for group in book["groups"]:
        for item in (group, *group["points"]):
            name = item["id"]
            if name in expected or not re.fullmatch(r"(ch|p)[0-9]+", name):
                raise ValueError("片段编号不合法")
            expected[name] = item["stop"]-item["start"]
    if not expected or expected.keys() != book["files"].keys():
        raise ValueError("清单不完整")
    for name, n in expected.items():
        r = book["files"][name]
        clip = out/"片段"/name/"clip.mp4"
        encoded = (out/"媒体"/(name+".js")).read_bytes()
        start = b'window.receiveClip("'+name.encode("ascii")+b'","'
        if not encoded.startswith(start) or not encoded.endswith(b'");\n'):
            raise ValueError("片段格式异常")
        digest = hashlib.sha256(base64.b64decode(encoded[len(start):-4], validate=True)).hexdigest()
        if (digest != r["sha256"] or n != r["frames"] or sha(clip) != digest
                or clip.stat().st_size != r["bytes"] or not (out/"媒体"/(name+".jpg")).is_file()):
            raise ValueError(f"片段校验不一致 {name}")


def page(out, name="index.html", library=False):
    if not name.endswith(".html") or Path(name).name != name:
        raise ValueError("使用当前目录内的新 HTML 文件名")
    book = json.loads((out/"moments.json").read_bytes())
    validate(out, book)
    book["library"] = library
    enhanced = out/"媒体"/"封面"
    book["posters"] = ("媒体/封面/" if (enhanced/"covers.json").is_file()
                       and all((enhanced/(key+".jpg")).is_file() for key in book["files"])
                       else "媒体/")
    template = (HERE.parent/"assets"/"moments.html").read_text(encoding="utf8")
    text = json.dumps(book, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    if template.count("__BOOK__") != 1:
        raise ValueError("页面模板缺失")
    with (out/name).open("x", encoding="utf8") as f:
        f.write(template.replace("__BOOK__", text))
    print("校验并生成", name, len(book["groups"]), "段", len(book["files"]), "个文件")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="action", required=True)
    create = commands.add_parser("prepare", help="批量截取并验证，原片只读")
    create.add_argument("edit", type=Path)
    create.add_argument("movie", type=Path)
    create.add_argument("output", type=Path)
    create.add_argument("--chapter", type=int)
    create.add_argument("--before", type=float, default=1.)
    create.add_argument("--after", type=float, default=1.5)
    create.add_argument("--width", type=int, choices=[640, 960, 1280, 1920], default=960)
    create.add_argument("--jobs", type=int, choices=[1, 2, 3, 4], default=2)
    render = commands.add_parser("page", help="核对预制结果并创建离线页面")
    render.add_argument("output", type=Path)
    render.add_argument("--name", default="index.html")
    render.add_argument("--library", action="store_true", help="提供返回上级高光技能库的链接")
    args = cli.parse_args()
    if args.action == "prepare":
        prepare(args.edit.resolve(strict=True), args.movie.resolve(strict=True), args.output,
                width=args.width, before=args.before, after=args.after, chapter=args.chapter, jobs=args.jobs)
    else:
        page(args.output, args.name, args.library)
