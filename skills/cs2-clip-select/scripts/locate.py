"""只读定位 CS2 剪辑工程与媒体。仅查指定工程、工作目录及约定的卡点剪辑目录。"""
from __future__ import annotations

import argparse
from bisect import bisect_right
from collections import defaultdict
import importlib.util
import json
from pathlib import Path
import shutil
import sys


def find(root):
    seen = set()
    for repo in (root, root/"cs2-clip-kit", root.parent/"cs2-clip-kit"):
        for p in (repo/"剪辑表.json", repo/"edit.json", repo/"工程"/"剪辑表.json"):
            if p.is_file() and p.resolve() not in seen:
                seen.add(p.resolve())
                yield p.resolve()
        for bucket in (repo/"outputs"/"卡点剪辑", repo/"outputs"/"projects"):
            if bucket.is_dir():
                for p in sorted(bucket.glob("*/工程/剪辑表.json")) + sorted(bucket.glob("*/edit.json")):
                    if p.resolve() not in seen:
                        seen.add(p.resolve())
                        yield p.resolve()


def event_index(data, player=None, chapter=None, same_tick=False):
    """编号与 segment.py 一致。先按原片编号再筛选，不会因筛选从 1 重排。"""
    edges = [c["frame"] for c in data.get("chapters", [])] or [0]
    if edges[0] != 0 or edges != sorted(set(edges)) or edges[-1] >= data["frames"]:
        raise ValueError("章节无效")
    if chapter is not None and not 1 <= chapter <= len(edges):
        raise ValueError("章节超出范围")
    shots = [c["keys"][0][0] for c in data["cuts"]]
    groups = defaultdict(list)
    for e in data["events"]:
        if type(e["frame"]) is not int or not 0 <= e["frame"] < data["frames"]:
            raise ValueError("事件帧无效")
        groups[e["frame"]].append(e)
    result = []
    for pos, (frame, rows) in enumerate(sorted(groups.items()), 1):
        ch = bisect_right(edges, frame)
        if chapter is not None and ch != chapter:
            continue
        if player and not any(r["player"].strip().casefold() == player.strip().casefold() for r in rows):
            continue
        if same_tick and (len(rows) < 2 or len({(r["src"], r["tick"]) for r in rows}) != 1):
            continue
        result.append(dict(position=pos, chapter=ch, shot=bisect_right(shots, frame),
                           frame=frame, seconds=round(frame/60, 6), count=len(rows),
                           people=[dict(player=r["player"], other=r["other"], tick=r["tick"])
                                   for r in rows]))
    return result


def inspect(path, repo=None, engine=None):
    data = json.loads(path.read_bytes())
    if any(k not in data for k in ("cuts", "events", "sources", "frames", "takes")):
        raise ValueError("缺少高光工程结构")
    base = path.parent
    group = base.parent if base.name == "工程" else base
    takes = (base/data["takes"]).resolve()
    roots = [base/"echoes"]
    if repo:
        roots += [repo/"src/edit/echoes", repo.parent/"cs2-clip-kit/src/edit/echoes"]
    if engine:
        roots = [engine.resolve()]
    found = [str(r) for r in roots if (r/"timeline.py").is_file() and (r/"build.py").is_file()]
    stems = [str(folder) for folder in (base/"分轨", base) if
             all((folder/(k+".wav")).is_file() for k in ("music", "game", "mix"))]
    movies = sorted({str(p.resolve()) for folder in (base, group) for p in folder.glob("*.mp4")})
    missing = []
    for key in data["sources"]:
        if Path(key).name != key or key in (".", "..", ""):
            raise ValueError("非法来源名")
        meta = takes/key/"record_meta.json"
        if not meta.is_file():
            missing.append(key)
            continue
        record = json.loads(meta.read_bytes())
        tail = Path(record["streams"]["take_dir"].replace("\\", "/")).name
        required = ["beauty/video.mp4", "audio.wav"]
        if record["plan"].get("depth"):
            required.append("depth/video.mp4")
        if not all((takes/key/tail/item).is_file() for item in required):
            missing.append(key)
    missing_music = [i+1 for i, row in enumerate(data.get("music", []))
                     if not (base/row["file"]).is_file()]
    return dict(edit=str(path), title=data.get("title"), frames=data["frames"], shots=len(data["cuts"]),
                kills=len(data["events"]), positions=len({x["frame"] for x in data["events"]}),
                chapters=[dict(id=i+1, name=c["title"], start_frame=c["frame"])
                          for i, c in enumerate(data.get("chapters", []))],
                takes=str(takes), source_count=len(data["sources"]), missing_takes=missing,
                missing_music_rows=missing_music, engine_candidates=found,
                stem_folders=stems, movie_candidates=movies)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo", type=Path, default=Path.cwd())
    p.add_argument("--edit", type=Path, help="直接指定剪辑表，不扫描输出目录")
    p.add_argument("--engine", type=Path, help="只查文件存在性，不执行引擎")
    p.add_argument("--events", action="store_true", help="列出本地片内事件、章节和镜头编号")
    p.add_argument("--player", help="按主角显示名查事件，保留原片编号")
    p.add_argument("--chapter", type=int)
    p.add_argument("--same-tick", action="store_true", help="只列同刻多杀位置")
    a = p.parse_args()
    repo = a.repo.resolve()
    paths = [a.edit.resolve(strict=True)] if a.edit else list(find(repo))
    report = dict(python=sys.version.split()[0], ffmpeg=bool(shutil.which("ffmpeg")),
                  ffprobe=bool(shutil.which("ffprobe")),
                  modules={k: bool(importlib.util.find_spec(k)) for k in
                           ("av", "cv2", "numpy", "scipy", "PIL", "demoparser2")},
                  projects=[], errors=[])
    for path in paths:
        try:
            result = inspect(path, repo, a.engine)
            if a.events or a.player or a.chapter is not None or a.same_tick:
                result["event_index"] = event_index(json.loads(path.read_bytes()), a.player,
                                                    a.chapter, a.same_tick)
            report["projects"].append(result)
        except (KeyError, TypeError, ValueError, OSError) as ex:
            report["errors"].append(dict(file=str(path), error=str(ex)))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if a.edit and report["errors"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
