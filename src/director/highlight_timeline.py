"""同一条 60 fps 剪辑时间线供画面、原声、字幕、卡点和复盘共用。"""
from __future__ import annotations

import math
from collections import Counter

from highlight_plan import HZ
from highlight_qc import check_shot, vertical_crop

FPS = 60
# 取整到下一帧后再留一小段绘制余量。不会把后续信息提前写入字幕。
HOLD = 6


def source_frame(take, tick):
    return math.ceil((tick - take["tick0"]) * take["frames"] / (take["tick1"] - take["tick0"]))


def tick_at(take, frame):
    return take["tick0"] + frame * (take["tick1"] - take["tick0"]) / take["frames"]


def _start(take, candidate, a, b, offset, beats):
    first = source_frame(take, a)
    actions = [k["tick"] for k in candidate["kills"] if a <= k["tick"] < b]
    if not actions or not beats:
        return first, None
    # 一组只选一个重点。仅改变切入点，不动连续动作的速度或间隔。
    anchor = actions[-1]
    raw = source_frame(take, anchor)
    beat = min(beats, key=lambda t: abs(t * FPS - (offset + raw - first)))
    aligned = offset + raw - round(beat * FPS)
    if (abs(aligned - first) > .215 * FPS or aligned < 0
            or aligned > source_frame(take, actions[0]) - FPS
            or (a <= (candidate["clutch_start"] or -1) < b
                and aligned > source_frame(take, candidate["clutch_start"]) - .45 * FPS)):
        return first, None
    return aligned, dict(tick=anchor, seconds=beat, frame=offset + raw - aligned,
                         error_ms=round(1000 * ((offset + raw - aligned) / FPS - beat), 2))


def _state(candidate, tick):
    # 离开上一段后，跳过的死亡也必须反映在新镜头中。
    events = candidate["events"]
    next_event = next((e for e in events if e["tick"] >= tick), None)
    return next_event["before"] if next_event else events[-1]["after"]


def _events(candidate, take, start, stop, offset):
    kills = {(k["tick"], k["seq"]): i for i, k in enumerate(candidate["kills"], 1)}
    for row in candidate["events"]:
        f = source_frame(take, row["tick"])
        if not start <= f < stop:
            continue
        value = dict(row, frame=offset + f - start, show=offset + f - start + HOLD)
        if row["kind"] == "kill":
            value["count"] = kills[(row["tick"], row["seq"])]
        if row["kind"] == "ally_out" and row["tick"] == candidate["clutch_start"]:
            value["clutch"] = candidate["clutch_vs"]
        yield value
    end = source_frame(take, candidate["end_tick"])
    if start <= end < stop:
        yield dict(kind="result", tick=candidate["end_tick"], frame=offset + end - start,
                   show=offset + end - start + HOLD, won=candidate["won"],
                   clutch_win=candidate["clutch_win"])


def build_timeline(items, beats=()):
    """items 中的每一项由回合标识、场次、候选回合和经过校验的主录组成。"""
    clips, chapters = [], []
    frame = 0
    for key, match, c, take in items:
        if any(ch["key"] == key for ch in chapters):
            raise ValueError(f"重复回合 {key}")
        first = frame
        covered = Counter()
        previous = None
        for a, b in c["spans"]:
            start, beat = _start(take, c, a, b, frame, beats)
            stop = source_frame(take, b)
            if not (0 <= start < stop <= take["frames"]) or (previous and start < previous):
                raise ValueError(f"{key} 源区间重叠或越界")
            low, high = start / FPS, stop / FPS
            qc = check_shot(take["metrics"], low, high, "pov")
            if qc["reasons"]:
                raise ValueError(f"{key} 主录异常，停止出片 {qc['reasons']}")
            events = list(_events(c, take, start, stop, frame))
            end = frame + stop - start
            for e in events:
                if e["kind"] == "kill":
                    if e["show"] >= end:
                        raise ValueError(f"{key} 击杀被切断")
                    covered[(e["tick"], e["seq"])] += 1
            tick0, tick1 = tick_at(take, start), tick_at(take, stop)
            clips.append(dict(key=key, round=c["round"], side=c["side"], start=frame, end=end,
                              src=start, tick0=tick0, tick1=tick1, events=events,
                              initial=_state(c, tick0), beat=beat,
                              gap=round((start - previous) / FPS, 2) if previous else 0,
                              crop=vertical_crop(take["metrics"], low, high), qc=qc))
            previous = stop
            frame = end
        if covered != Counter((k["tick"], k["seq"]) for k in c["kills"]):
            raise ValueError(f"{key} 击杀有重复或遗漏")
        if c["clutch_win"] and not any(e["kind"] == "result" and e["show"] < frame
                                       for e in clips[-1]["events"]):
            raise ValueError(f"{key} 缺少残局结果")
        chapters.append(dict(key=key, start=first, end=frame, map=match["map"], player=match["player"],
                             round=c["round"], side=c["side"], kills=len(c["kills"])))
    if not clips:
        raise ValueError("没有可用片段")
    return dict(fps=FPS, frames=frame, chapters=chapters, clips=clips)
