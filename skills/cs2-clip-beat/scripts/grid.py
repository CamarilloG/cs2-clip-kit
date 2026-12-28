"""复算已编排的节拍，或为真实音乐的已知拍速与首拍生成画面锚点。只使用时间信息。"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from fractions import Fraction
import json
import math
from pathlib import Path

FPS = 60


def fit(rows):
    """已知 beat 和秒数时回归 t=origin+period*beat。无法确定时保留空值。"""
    by_beat = {}
    for row in rows:
        b, t = float(row["beat"]), float(row["time"])
        if not all(math.isfinite(x) for x in (b, t)):
            raise ValueError("节拍值必须有限")
        if b in by_beat and abs(by_beat[b]-t) > 1e-6:
            raise ValueError("同一个拍号对应多个时刻。重复曲段请分配不同的 track")
        by_beat[b] = t
    if len(by_beat) < 2:
        return {"bpm": None, "origin": None, "max_deviation_ms": None, "anchors": len(by_beat)}
    x = sum(by_beat)/len(by_beat)
    y = sum(by_beat.values())/len(by_beat)
    slope = sum((b-x)*(t-y) for b, t in by_beat.items()) / sum((b-x)**2 for b in by_beat)
    if slope <= 0:
        raise ValueError("拍号与目标时刻方向相反")
    origin = y-x*slope
    delta = max(abs(origin+b*slope-t) for b, t in by_beat.items())
    return dict(bpm=round(60/slope, 6), origin=round(origin, 9),
                max_deviation_ms=round(delta*1000, 6), anchors=len(by_beat))


def audit(data):
    groups, positions = defaultdict(list), defaultdict(list)
    ties, unscored = {}, 0
    deltas = []
    for row in data["events"]:
        frame, t = row["frame"], row["time"]
        if type(frame) is not int or not 0 <= frame < data["frames"] or not math.isfinite(t):
            raise ValueError("事件超出时间线")
        if abs(frame/FPS-t) > .50001/FPS:
            raise ValueError(f"第 {frame} 帧超出半帧取整误差")
        source = data["sources"][row["src"]]
        k = (source.get("sha256") or row["src"], row["tick"], row.get("group", row["src"]))
        entry = (frame, row["track"], row["beat"])
        if ties.setdefault(k, entry) != entry:
            raise ValueError(f"同一组同一 tick 被拆到不同帧或拍点 {row['tick']}")
        if row["beat"] is None:
            unscored += 1
        else:
            groups[row["track"]].append(row)
        positions[frame].append(row)
        deltas.append(abs(frame/FPS-t)*1000)
    nodes = []
    for frame, entries in sorted(positions.items()):
        if len({(r["tick"], r["track"], r["beat"], r["src"]) for r in entries}) != 1:
            raise ValueError(f"第 {frame} 帧存在不同来源或拍点，需核对")
        r = entries[0]
        nodes.append(dict(frame=frame, tick=r["tick"], beat=r["beat"], track=r["track"],
                          time=r["time"], count=len(entries)))
    return dict(events=len(data["events"]), positions=len(nodes), fps=FPS, unscored_events=unscored,
                max_rounding_ms=round(max(deltas, default=0.), 6),
                tracks={k: fit(v) for k, v in groups.items()}, nodes=nodes)


def plan(bpm, origin, duration, ticks=None, beats=None):
    bpm, t0, seconds = (Fraction(str(x)) for x in (bpm, origin, duration))
    if bpm <= 0 or seconds <= 0 or (seconds*bpm/60) > 100000 or abs(t0) > seconds*1000:
        raise ValueError("请检查拍速、原点与时长，最多列十万拍")
    n = math.ceil(seconds*FPS)
    if ticks is None:
        if beats is not None:
            raise ValueError("指定拍号时也需要给出事件 tick")
        values = range(math.ceil(-t0*bpm/60), math.ceil((seconds-t0)*bpm/60))
        pairs = [(None, Fraction(i)) for i in values]
    else:
        if not ticks or any(k < 0 for k in ticks) or ticks != sorted(ticks):
            raise ValueError("事件 tick 需按同一回合的先后顺序输入")
        unique = list(dict.fromkeys(ticks))
        if beats is None or len(unique) != len(beats):
            raise ValueError("每个不同 tick 指定一个拍号，同刻多杀共用一个拍号")
        pairs = list(zip(unique, map(Fraction, beats)))
    counts = Counter(ticks or [])
    result = []
    for tick, b in pairs:
        t = t0+b*60/bpm
        frame = round(t*FPS)
        if t < 0 or t >= seconds or frame >= n:
            if ticks is not None:
                raise ValueError("指定拍点落在输出范围外")
            continue
        if result and frame <= result[-1]["frame"]:
            raise ValueError("两个不同落点次序错误或过近，无法在当前帧率下分开")
        item = dict(beat=float(b), time=float(t), frame=frame,
                    rounding_ms=round(float(frame/FPS-t)*1000, 6))
        if tick is not None:
            item.update(tick=tick, count=counts[tick])
            if result:
                prev = result[-1]
                item["average_speed"] = round((tick-prev["tick"])*FPS/(64*(frame-prev["frame"])), 4)
        result.append(item)
    return dict(bpm=float(bpm), origin=float(t0), frames=n, fps=FPS, positions=len(result),
                events=len(ticks or []), nodes=result)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    commands = p.add_subparsers(dest="action", required=True)
    a = commands.add_parser("audit", help="检查剪辑表的目标拍点，不据此判断音乐本身")
    a.add_argument("edit", type=Path)
    b = commands.add_parser("plan", help="生成单个匀速曲段的拍点，可绑定一串事件")
    for name in ("bpm", "origin", "duration"):
        b.add_argument("--"+name, required=True, help="BPM 或秒数，支持小数和分数")
    b.add_argument("--ticks", nargs="+", type=int)
    b.add_argument("--beats", nargs="+", help="每个唯一 tick 一个拍号，可用分数")
    for cmd in (a, b):
        cmd.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    if args.action == "audit":
        result = audit(json.loads(args.edit.read_bytes()))
    else:
        result = plan(args.bpm, args.origin, args.duration, args.ticks, args.beats)
    args.output.parent.mkdir(exist_ok=True, parents=True)
    with args.output.open("x", encoding="utf8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(json.dumps({k: v for k, v in result.items() if k != "nodes"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
