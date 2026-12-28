"""从剪辑表定位需要看片的时刻，抽取分镜或事件图。可选完整验收与成片混音延时检查。"""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import sys

import av
import cv2 as cv
import numpy as np


def chapter_span(doc, chapter=None):
    if chapter is None:
        return 0, doc["frames"]
    edges = [c["frame"] for c in doc["chapters"]]+[doc["frames"]]
    if not 1 <= chapter < len(edges) or edges[0] or any(a >= b for a, b in zip(edges, edges[1:])):
        raise ValueError("章节范围无效")
    return tuple(edges[chapter-1:chapter+1])


def positions(edit, mode, chapter=None, verification=None):
    lo, hi = chapter_span(edit.data, chapter)
    events = Counter(e["frame"] for e in edit.events if lo <= e["frame"] < hi)
    reasons = {}

    def at(frame, reason):
        if lo <= frame < hi:
            reasons.setdefault(int(frame), set()).add(reason)

    if mode in ("events", "both", "details"):
        for t, count in events.items():
            at(t, f"event x{count}")
            if mode == "details":
                for shift in (-8, -3, 3, 8, 16):
                    at(t+shift, f"event {t} {shift:+}")
    if mode in ("both", "shots"):
        for index, c in enumerate(edit.cuts, 1):
            a, b = max(lo, c.start), min(hi, c.stop)
            if a >= b:
                continue
            for f in (.12, .5, .88):
                at(a+int(f*(b-a)), f"shot {index}")
    if verification:
        for key in ("bright", "dark", "freeze"):
            for a, b in verification["video"][key]:
                if a >= hi or b <= lo:
                    continue
                for t in (a-4, a, (a+b)//2, b-1, b+4):
                    at(t, key)
    if not reasons:
        at(lo, "start")
        at(hi-1, "end")
    return [dict(frame=t, seconds=round(t/60, 6), reason=sorted(r)) for t, r in sorted(reasons.items())]


def contact(movie, info, frames, out, width):
    cols, rows = 4, 5
    height = width*9//16
    cv.setNumThreads(1)
    page = np.zeros((rows*(height+22), cols*width, 3), dtype=np.uint8)
    paths = []
    with av.open(str(movie)) as src:
        v = src.streams.video[0]
        v.codec_context.thread_count = 3
        if v.average_rate != 60 or v.frames != frames or (v.start_time or 0) != 0:
            raise ValueError("视频帧数、起点、帧率与时间线不一致")
        v0 = info[0]["frame"]
        if v0 > 120:
            src.seek(max(0, int(v0/(60*float(v.time_base)))-2), stream=v, backward=True)
        cursor = 0
        for raw in src.decode(v):
            if raw.pts is None or raw.is_corrupt:
                raise ValueError("缺少有效帧时间戳")
            pos = float(raw.pts*raw.time_base)*60
            want = info[cursor]["frame"]
            if pos < want-.01:
                continue
            if abs(pos-want) > .01:
                raise ValueError(f"未找到所需帧 {want}")
            a, b = divmod(cursor % (cols*rows), cols)
            y, x = a*(height+22), b*width
            item = info[cursor]
            im = raw.reformat(width=width, height=height, format="bgr24", threads=1).to_ndarray()
            page[y:y+height, x:x+width] = im
            note = f"F{want} / {want/60:.3f}s   "+", ".join(item["reason"])
            band = page[y+height:y+height+22, x:x+width]
            band[:] = (20, 20, 20)
            cv.putText(band, note, (5, 16), cv.FONT_HERSHEY_SIMPLEX,
                       min(.41, width/(max(1, len(note))*20.)), (175, 213, 245), 1, cv.LINE_AA)
            cursor += 1
            if cursor % (rows*cols) == 0 or cursor == len(info):
                path = out/f"sheet-{len(paths)+1:03}.jpg"
                ok, data = cv.imencode(".jpg", page[:y+height+22], [cv.IMWRITE_JPEG_QUALITY, 94])
                if not ok:
                    raise ValueError("无法输出复查图")
                with path.open("xb") as f:
                    f.write(data.tobytes())
                paths.append(path.name)
                page.fill(0)
            if cursor == len(info):
                break
        if cursor != len(info):
            raise ValueError("成片在最后一个请求帧之前结束")
    return paths


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("edit", type=Path)
    p.add_argument("movie", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--engine", type=Path, required=True)
    p.add_argument("--chapter", type=int, help="只限定抽帧章节，完整验收仍核对整片")
    p.add_argument("--mode", choices=["events", "shots", "both", "details", "issues"], default="events")
    p.add_argument("--width", type=int, choices=[240, 320, 480], default=320)
    p.add_argument("--full", action="store_true", help="额外做整片质量与封装检查")
    p.add_argument("--mix", type=Path, help="原始混音 WAV，仅配合 --full")
    args = p.parse_args()
    if (args.mix or args.mode == "issues") and not args.full:
        p.error("--mix 或 --mode issues 需要 --full")
    for name in ("timeline.py", "verify.py"):
        (args.engine/name).resolve(strict=True)
    sys.path.insert(0, str(args.engine.resolve()))
    from timeline import Edit
    from verify import inspect
    edit = Edit(args.edit, sources=False)
    chapter_span(edit.data, args.chapter)
    args.output.mkdir(parents=True, exist_ok=False)
    report = dict(scope="full" if args.full else "samples", sheet_chapter=args.chapter,
                  mix_reference=bool(args.mix), technical_passed=None, visual_review="pending")
    if args.full:
        result = inspect(edit, args.movie.resolve(strict=True), args.mix)
        report.update(technical_passed=result["passed"], verification=result)
    marks = positions(edit, args.mode, args.chapter, report.get("verification"))
    sheets = contact(args.movie, marks, edit.frames, args.output, args.width)
    report.update(sheets=sheets, requested=marks)
    with (args.output/"check.json").open("x", encoding="utf8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2, allow_nan=False)
    print("抽帧", len(marks), "复查图", len(sheets), "整片技术验收", report["technical_passed"],
          "观感需人工判断")
    if report["technical_passed"] is False:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
