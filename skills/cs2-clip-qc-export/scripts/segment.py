"""从 60 fps 成片按章节、事件位置或帧区间导出独立 MP4。原成片与剪辑表只读。"""
from __future__ import annotations

import argparse
from collections import Counter
from fractions import Fraction
import json
import math
from pathlib import Path
import subprocess

FPS, SR = 60, 48_000


def interval(data, *, chapter=None, event=None, frames=None, before=1.0, after=1.5):
    n = data["frames"]
    if type(n) is not int or n <= 0:
        raise ValueError("无效的总帧数")
    marks = Counter(e["frame"] for e in data["events"])
    if any(type(f) is not int or not 0 <= f < n for f in marks):
        raise ValueError("事件帧超出时间线")
    chapters = data.get("chapters") or [{"frame": 0, "title": "全片"}]
    edges = [c["frame"] for c in chapters] + [n]
    if edges[0] != 0 or any(type(x) is not int for x in edges) or any(
            a >= b for a, b in zip(edges, edges[1:])):
        raise ValueError("章节边界不连续")
    if sum(x is not None for x in (chapter, event, frames)) != 1:
        raise ValueError("只选择一种范围")
    limit = None
    if chapter is not None:
        if not 1 <= chapter <= len(chapters):
            raise ValueError("章节编号从 1 开始，且不能大于章节数")
        lo, hi = edges[chapter-1:chapter+1]
    elif event is not None:
        if not 1 <= event <= len(marks):
            raise ValueError("事件位置按唯一事件帧排序，从 1 开始")
        if not all(math.isfinite(x) for x in (before, after)) or before < 0 or after <= 0:
            raise ValueError("前留为非负秒数，后留为正秒数")
        target = sorted(marks)[event-1]
        a, b = next((x, y) for x, y in zip(edges, edges[1:]) if x <= target < y)
        expected_lo, expected_hi = round(before*FPS), max(1, round(after*FPS))
        lo = max(a, target-expected_lo)
        hi = min(b, target+expected_hi)
        limit = dict(position=event, chapter=edges.index(a)+1, target_frame=target,
                     requested_frames=[expected_lo, expected_hi], actual_frames=[target-lo, hi-target],
                     actual_seconds=[round((target-lo)/FPS, 6), round((hi-target)/FPS, 6)],
                     limited_by=[name for name, reduced in (
                         ("chapter_start", target-lo < expected_lo),
                         ("chapter_end", hi-target < expected_hi)) if reduced])
    else:
        lo, hi = frames
    if type(lo) is not int or type(hi) is not int or not 0 <= lo < hi <= n:
        raise ValueError("导出帧范围无效，出帧不含在内")
    hits = [{"source_frame": f, "frame": f-lo, "count": marks[f]} for f in sorted(marks)
            if lo <= f < hi]
    return dict(start=lo, stop=hi, frames=hi-lo, seconds=(hi-lo)/FPS, fps=FPS,
                events=hits, kills=sum(h["count"] for h in hits), event_window=limit)


def check(path, count, size=None):
    raw = subprocess.check_output(["ffprobe", "-v", "error", "-show_streams",
                                   "-of", "json", str(path)])
    info = json.loads(raw)["streams"]
    v, a = (next((s for s in info if s["codec_type"] == kind), None)
            for kind in ("video", "audio"))
    if not v or not a or Fraction(v["avg_frame_rate"]) != FPS or int(v["nb_frames"]) != count:
        raise ValueError("需使用与剪辑表帧数一致的 60 fps 成片")
    wh = (v["width"], v["height"])
    if size is not None and wh != size:
        raise ValueError("输出尺寸不符")
    if int(a["sample_rate"]) != SR or a["channels"] != 2:
        raise ValueError("需要 48 kHz 双声道成片")
    if any(abs(float(s["start_time"])) > .001 or
           abs(float(s["duration"])-count/FPS) > .001 for s in (a, v)):
        raise ValueError("音画时间不符合逐帧导出要求")
    if not all(v.get(k) == "bt709" for k in ("color_space", "color_transfer", "color_primaries")):
        raise ValueError("仅支持已标记为 BT.709 的 SDR 成片")
    return wh


def extract(video, n, item, folder, width=None):
    orig = check(video, n)
    size = orig if not width else (width, width*9//16)
    if width and (width > orig[0] or orig[0]*9 != orig[1]*16):
        raise ValueError("不自动放大或改变原片宽高比")
    folder.mkdir(parents=True, exist_ok=False)
    target = folder/"clip.mp4"
    lo, hi = item["start"], item["stop"]
    # 先准确定位到前一个完整秒，再以整数帧和采样点切割，避开关键帧吸附。
    seek = max(0, lo//FPS-1)
    a, b = lo-seek*FPS, hi-seek*FPS
    vf = f"trim=start_frame={a}:end_frame={b},setpts=PTS-STARTPTS"
    if size != orig:
        vf += f",scale={size[0]}:{size[1]}:flags=lanczos,setsar=1"
    af = f"atrim=start_sample={a*(SR//FPS)}:end_sample={b*(SR//FPS)},asetpts=PTS-STARTPTS"
    subprocess.run([
        "ffmpeg", "-nostdin", "-xerror", "-v", "error", "-n", "-threads", "3",
        "-ss", str(seek), "-i", str(video), "-map", "0:v:0", "-map", "0:a:0",
        "-map_metadata", "-1", "-map_chapters", "-1", "-filter_threads", "2",
        "-vf", vf, "-af", af, "-c:v", "libx264", "-threads", "4", "-preset", "fast",
        "-crf", "16", "-pix_fmt", "yuv420p", "-colorspace", "bt709", "-color_trc",
        "bt709", "-color_primaries", "bt709", "-c:a", "aac", "-b:a", "320k",
        "-video_track_timescale", "60000", "-movie_timescale", "60000",
        "-movflags", "+faststart", str(target)], check=True)
    check(target, item["frames"], size)
    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-xerror", "-threads", "3",
                    "-i", str(target), "-map", "0:v:0", "-map", "0:a:0", "-f", "null", "-"],
                   check=True)
    result = dict(item, size=list(size), decoded=True)
    with (folder/"clip.json").open("x", encoding="utf8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("edit", type=Path)
    p.add_argument("movie", type=Path)
    p.add_argument("output", type=Path, help="一个尚不存在的新目录")
    selection = p.add_mutually_exclusive_group(required=True)
    selection.add_argument("--chapter", type=int)
    selection.add_argument("--event", type=int, help="唯一事件帧位置，从 1 开始")
    selection.add_argument("--frames", type=int, nargs=2, metavar=("START", "STOP"))
    p.add_argument("--before", type=float, default=1.)
    p.add_argument("--after", type=float, default=1.5)
    p.add_argument("--width", type=int, choices=[640, 960, 1280, 1920])
    p.add_argument("--plan", action="store_true", help="只核对输入和显示区间，不写文件")
    args = p.parse_args()
    data = json.loads(args.edit.read_bytes())
    item = interval(data, chapter=args.chapter, event=args.event, frames=args.frames,
                    before=args.before, after=args.after)
    video = args.movie.resolve(strict=True)
    if args.plan:
        check(video, data["frames"])
    else:
        item = extract(video, data["frames"], item, args.output, args.width)
    print(json.dumps(item, ensure_ascii=False))


if __name__ == "__main__":
    main()
