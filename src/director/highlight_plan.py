"""从正式 Demo 生成可复查的回合候选、事件和保留区间。所有区间均为左闭右开。"""
from __future__ import annotations

from collections import defaultdict
from itertools import groupby
from pathlib import Path

from demo_core import PARAMS, load_core, resolve_player

HZ = PARAMS["tickrate"]
SIDE = {2: "T", 3: "CT"}


def live_snapshots(demo: str, deaths: list[dict]) -> dict[int, dict[str, int]]:
    """取事件前一 tick 的存活名单，断线、重连或缺员时不套用标准五人阵容。"""
    from demoparser2 import DemoParser

    ticks = sorted({d["tick"] - 1 for d in deaths})
    if not ticks:
        return {}
    frame = DemoParser(str(demo)).parse_ticks(["team_num", "is_alive"], ticks=ticks)
    live = defaultdict(dict)
    uncertain = set()
    for p in frame.itertuples(index=False):
        if not p.is_alive or p.team_num not in SIDE:
            continue
        sid = str(p.steamid)
        if not sid.isdigit() or sid == "0" or sid in live[p.tick]:
            uncertain.add(p.tick)
        live[p.tick][sid] = int(p.team_num)
    return {t: roster for t, roster in live.items() if t not in uncertain}


def _counts(roster, side):
    if not roster or not side:
        return None
    return [sum(t == side for t in roster.values()), sum(t == 5 - side for t in roster.values())]


def _flags(d):
    return [name for key, name in (("headshot", "爆头"), ("penetrated", "穿墙"), ("thrusmoke", "穿烟"),
                                  ("attackerblind", "被闪"), ("noscope", "未开镜"))
            if d.get(key)]


def player_kills(deaths, sid):
    """按回合内的事件顺序排除误伤、自杀和本人阵亡后才发生的击杀。"""
    for row in deaths:
        if row["user_steamid"] == sid:
            return
        team = row.get("attacker_team_num")
        if row["attacker_steamid"] == sid and team in SIDE and row.get("user_team_num") == 5 - team:
            yield row


def _events(deaths, sid, side, rosters):
    # 同一 tick 的多条事件共用一份前置快照，按 seq 逐条扣减。
    personal = {(d["tick"], d.get("seq", 0)) for d in player_kills(deaths, sid)}
    for tick, rows in groupby(deaths, key=lambda d: d["tick"]):
        roster = rosters.get(tick - 1, {}).copy()
        for d in rows:
            victim = d["user_steamid"]
            team = d.get("user_team_num")
            if team not in SIDE or roster.get(victim) != team:
                roster.clear()
            before = _counts(roster, side)
            alive = roster.get(sid) == side
            roster.pop(victim, None)
            after = _counts(roster, side)
            if victim == sid:
                kind = "death"
            elif (tick, d.get("seq", 0)) in personal:
                kind = "kill"
            else:
                kind = "ally_out" if team == side else "other"
            yield dict(tick=tick, seq=int(d.get("seq", 0)), kind=kind,
                       before=before, after=after, target_alive=alive,
                       flags=_flags(d) if kind == "kill" else [])


def _windows(r, kills, clutch_start, won_clutch, death_tick):
    """保留整组连续动作，分段跳过长空档。决胜与进入残局优先。"""
    lo = r["freeze_end_tick"]
    hi = min(r["end_tick"] + 96, r["window_end_tick"] - 1)
    if death_tick is not None:
        hi = min(hi, death_tick + 8)
    anchors = [(k["tick"] - 116, k["tick"] + 76) for k in kills]
    if won_clutch:
        anchors += [(clutch_start - 54, clutch_start + 80), (r["end_tick"] - 86, r["end_tick"] + 96)]
    elif r["end_tick"] - kills[-1]["tick"] <= 2 * HZ:
        anchors.append((r["end_tick"] - 32, r["end_tick"] + 96))
    spans = []
    for a, b in sorted(anchors):
        a, b = max(lo, a), min(hi, b)
        if b <= a:
            continue
        if spans and a - spans[-1][1] <= (2.1 if won_clutch else 1.1) * HZ:
            spans[-1][1] = max(spans[-1][1], b)
        else:
            spans.append([a, b])
    return spans


def analyze_round(r: dict, deaths: list[dict], sid: str, rosters: dict) -> dict | None:
    """回合胜负与主角个人贡献分开。只保留主角存活期间的有效对手击杀。"""
    rows = sorted((d for d in deaths if r["freeze_end_tick"] <= d["tick"] <= r["end_tick"]),
                  key=lambda d: (d["tick"], d.get("seq", 0)))
    sides = {d.get("attacker_team_num") for d in rows if d["attacker_steamid"] == sid
             and d.get("attacker_team_num") in SIDE}
    if len(sides) != 1:
        return None
    side = sides.pop()
    events = list(_events(rows, sid, side, rosters))
    death = next((e["tick"] for e in events if e["kind"] == "death"), None)
    kills = [e for e in events if e["kind"] == "kill"]
    if not kills:
        return None
    won = SIDE[side] == r["winner_side"]
    clutch_start = None
    clutch_index = 0
    vs = 0
    for i, e in enumerate(events):
        if not e["target_alive"] or not e["before"]:
            continue
        if e["kind"] == "ally_out" and e["after"][0] == 1 and e["after"][1] > 0:
            clutch_start, vs, clutch_index = e["tick"], e["after"][1], i
            break
        if e["kind"] == "kill" and e["before"][0] == 1:
            clutch_start, vs, clutch_index = e["tick"], e["before"][1], i
            break
    if vs and not any(k["tick"] >= clutch_start and k["before"] and k["before"][0] == 1
                      and k["target_alive"] for k in kills):
        vs, clutch_start = 0, None
    won_clutch = bool(vs and won and death is None and
                      all(e["after"] and e["after"][0] == 1 and e["target_alive"]
                          for e in events[clutch_index:]))
    close = sum(b["tick"] - a["tick"] <= 2 * HZ for a, b in zip(kills, kills[1:]))
    hs = sum("爆头" in k["flags"] for k in kills)
    special = sum(bool(set(k["flags"]) - {"爆头"}) for k in kills)
    decisive = kills[-1]["tick"] == r["end_tick"] and won and kills[-1]["after"] == [1, 0]
    spans = _windows(r, kills, clutch_start, won_clutch, death)
    # 分值只用于同批次排序。胜负、连贯性、稀有动作、镜头成本均可回查。
    score = {"多杀": max(0, len(kills) - 1) * 18, "连续动作": close * 11,
             "爆头": hs * 2, "特殊动作": min(special, 2) * 6,
             "残局获胜": 22 + 10 * vs if won_clutch else 0,
             "决胜": 6 if decisive else 0, "回合胜利": 8 if won else 0,
             "跳切": -3 * (len(spans) - 1)}
    return dict(round=r["round"], side=SIDE[side], won=won, kills=kills, events=events,
                end_tick=r["end_tick"], freeze_end_tick=r["freeze_end_tick"], death_tick=death,
                window_end_tick=r["window_end_tick"], clutch_start=clutch_start,
                clutch_vs=vs, clutch_win=won_clutch, spans=spans, score=sum(score.values()),
                reasons=score, headshots=hs, close_pairs=close)


def analyze_match(demo: str, query: str) -> dict:
    core = load_core(demo)
    player = resolve_player(core["players"], query)
    sid = player["steamid"]
    grouped = defaultdict(list)
    for d in core["deaths"]:
        grouped[d["round"]].append(d)
    rosters = live_snapshots(demo, core["deaths"])
    candidates = []
    for r in core["rounds"]:
        info = analyze_round(r, grouped[r["round"]], sid, rosters)
        if info:
            candidates.append(info)
    candidates.sort(key=lambda v: (-v["score"], v["round"]))
    return {"demo": str(Path(demo).resolve()), "sha256": core["parse_record"]["key"]["demo_sha256"],
            "player": player["name"], "sid": sid, "map": core["match"]["map_name"],
            "rounds": len(core["rounds"]), "candidates": candidates}


def select_rounds(match: dict, limit: int = 4, rounds: list[int] | None = None) -> list[dict]:
    if rounds is not None:
        choices = {c["round"]: c for c in match["candidates"]}
        missing = set(rounds) - set(choices)
        if missing or len(rounds) != len(set(rounds)) or not rounds:
            raise ValueError(f"指定回合为空、重复或没有有效击杀 {sorted(missing)}")
        return [choices[n] for n in rounds]
    if limit < 1:
        raise ValueError("回合数必须为正")
    candidates = [c for c in match["candidates"] if len(c["kills"]) >= 2 or c["clutch_win"]]
    chosen = (candidates or match["candidates"])[:limit]
    if not chosen:
        raise ValueError("没有可录制的有效片段")
    return sorted(chosen, key=lambda x: x["round"])
