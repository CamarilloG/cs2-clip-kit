"""将一个已采集的候选回合做成新的单机位工程。可绑定给定音乐网格，不依赖旧成片。"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import sys

FPS, HZ = 60, 64


def choose(rows, pick=None):
    selected = [x for x in rows if pick is None or x["id"] == pick]
    if len(selected) != 1:
        raise ValueError("请用 --pick 指定一个唯一候选 id")
    return selected[0]


def anchors(row, first, last, grid=None):
    ticks = row["ticks"]
    if not ticks or ticks != sorted(ticks) or not first < ticks[0] <= ticks[-1] < last:
        raise ValueError("入点和出点必须包住完整事件组并保留前后画面")
    marks = Counter(ticks)
    if grid is not None:
        frames = grid["frames"]
        nodes = grid["nodes"]
        if (grid["fps"] != FPS or len(nodes) != len(marks)
                or grid.get("events") != len(ticks)
                or [(r["tick"], r["count"]) for r in nodes] != list(marks.items())):
            raise ValueError("网格与回合的事件数或 tick 不一致")
    else:
        frames = round((last-first)*FPS/HZ)
        nodes = [dict(tick=k, count=n, frame=round((k-first)*FPS/HZ),
                      time=(k-first)/HZ, beat=None) for k, n in marks.items()]
    keys = [[0, first]]+[[n["frame"], n["tick"]] for n in nodes]+[[frames, last]]
    if (any(type(f) is not int for f, _ in keys)
            or any(a[0] >= b[0] for a, b in zip(keys, keys[1:]))):
        raise ValueError("不同事件落在同一输出帧或范围外，请调整起止或拍号")
    if any(abs(r["frame"]-r["time"]*FPS) > .50001 for r in nodes):
        raise ValueError("事件目标秒数与帧不匹配")
    return frames, keys, {r["tick"]: r for r in nodes}


def validate_actor(row, meta):
    if (row["demo_sha256"] != meta["demo_sha256"] or row["map"] != meta["map_name"]
            or meta.get("round", row["round"]) != row["round"]):
        raise ValueError("候选、地图或回放与原录不一致")
    names = meta.get("pov_names") or [meta.get("player_name") or ""]
    if not row["player"] or row["player"].casefold() not in {s.strip().casefold() for s in names}:
        raise ValueError("原录未标明该选手，请改用含第一视角身份信息的主工程原录")
    if meta.get("player_steamid"):
        key = [row["demo_sha256"], row["round"], str(meta["player_steamid"])]
        derived = hashlib.sha256(json.dumps(key, separators=(",", ":")).encode()).hexdigest()[:20]
        if derived != row["id"]:
            raise ValueError("选手身份校验不符")


def build(args):
    from timeline import Edit, Source
    data = json.loads(args.shortlist.read_bytes())
    row = choose(data["rows"], args.pick)
    if data["tickrate"] != HZ or row["kills"] != len(row["ticks"]):
        raise ValueError("需要完整的 64 tick 候选")
    name = args.take.resolve(strict=True).name
    opts = {"sha256": row["demo_sha256"], "offset": args.offset}
    source = Source.load(args.take, opts)
    validate_actor(row, source.meta)
    start = max(row["start_tick"], math.ceil(source.meta["start_tick"]-source.offset*HZ))
    stop = min(row["end_tick"], math.floor(source.meta["start_tick"]+
               (source.count/source.fps-source.offset)*HZ))
    if args.bounds:
        a, b = args.bounds
        if not start <= a < b <= stop:
            raise ValueError("取段超出候选或原录的有效区间")
        start, stop = a, b
    grid = json.loads(args.grid.read_bytes()) if args.grid else None
    frames, keys, nodes = anchors(row, start, stop, grid)
    title = f"{row['map'].removeprefix('de_')} · {row['player']}"
    cut = dict(src=name, keys=keys, grade="base", group=row["id"],
               view=True, cross=False, db=-4.)
    events = []
    for t, hs, victim in zip(row["ticks"], row["headshots"], row["others"], strict=True):
        pt = nodes[t]
        events.append(dict(group=row["id"], src=name, frame=pt["frame"], tick=t, time=pt["time"],
                           track=args.track if grid else "原速", beat=pt["beat"],
                           player=row["player"], other=victim, side=row["side"], hs=hs))
    doc = dict(title=title, frames=frames, takes=str(args.take.resolve().parent),
               sources={name: opts}, cuts=[cut], chapters=[dict(frame=0, title=title)],
               events=events, music=[], titles=[], trim_db=-.65)
    if args.music:
        if not 0 <= args.start < 86400 or not -80 <= args.db <= 0:
            raise ValueError("需要有效的原曲入点与分轨音量")
        with args.music.open("rb") as f:
            sha = hashlib.file_digest(f, "sha256").hexdigest()
        doc["music"].append(dict(file=str(args.music.resolve()), sha256=sha, start=args.start,
                                 at=0, length=frames/FPS, db=args.db, fade=[.08, .24]))
    args.output.mkdir(exist_ok=False, parents=True)
    scratch = args.output/"draft.json"
    with scratch.open("x", encoding="utf8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2, allow_nan=False)
    edit = Edit(scratch)
    if doc["music"]:
        from sound import score
        score(doc, edit.base)
    edit.log(args.output)
    scratch.rename(args.output/"edit.json")
    print("帧数", frames, "击杀", len(events), "位置", len(nodes),
          "速度区间", [round(float(op(edit.cuts[0].speed)), 3) for op in (min, max)])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("shortlist", type=Path)
    p.add_argument("take", type=Path, help="含 record_meta.json 的第一视角录制目录")
    p.add_argument("output", type=Path)
    p.add_argument("--engine", type=Path, required=True)
    p.add_argument("--offset", type=float, required=True, help="该机位已核实的偏移秒数")
    p.add_argument("--pick", help="shortlist.json 中的候选 id")
    p.add_argument("--bounds", type=int, nargs=2, metavar=("START_TICK", "END_TICK"))
    p.add_argument("--grid", type=Path, help="grid.py plan 的输出。需以片段开头为 0 秒")
    p.add_argument("--track", default="曲段 1")
    p.add_argument("--music", type=Path, help="本地允许使用的真实录音")
    p.add_argument("--start", type=float, default=0.)
    p.add_argument("--db", type=float, default=-9.)
    ns = p.parse_args()
    for f in ("timeline.py", "sound.py"):
        (ns.engine/f).resolve(strict=True)
    sys.path.insert(0, str(ns.engine.resolve()))
    build(ns)
