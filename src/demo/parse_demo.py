"""从 CS2 demo 里取出集锦解说要用的「特殊节点」，输出 nodes.json。

用法：
  .venv/Scripts/python src/demo/parse_demo.py match.dem --player 名字或SteamID64 -o nodes.json
  # 可选：把 demo 时间换算成集锦视频时间（每个片段一个锚点，见 --anchor）
  .venv/Scripts/python src/demo/parse_demo.py match.dem --player xxx --anchor 12345:3.20 --anchor 45678:21.75

--anchor TICK:VIDEO_SEC 表示「demo 的 TICK 这一刻，出现在视频的 VIDEO_SEC 秒」。
每个击杀会用它之前最近的那个锚点换算（集锦是剪过的，每段需要自己的锚点）。
不给锚点时只输出 demo 内时间。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from dataclasses import dataclass, field, asdict

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from demo_core import load_core, resolve_player

TEAM_NAME = {2: "T", 3: "CT"}
MULTI_KILL_GAP_SEC = 5.0  # 同一人相邻击杀间隔小于它，算同一波多杀
SPECIAL_FLAGS = {  # player_death 事件里的布尔字段 -> 中文标签
    "headshot": "爆头",
    "penetrated": "穿墙",
    "noscope": "盲狙",
    "thrusmoke": "穿烟",
    "attackerblind": "被闪着杀",
    "attackerinair": "空中击杀",
}
SPECIAL_WEAPONS = {"knife": "刀杀", "taser": "电击枪", "hegrenade": "雷杀", "inferno": "火杀"}


@dataclass
class Kill:
    tick: int
    round: int
    demo_sec: float
    victim: str
    weapon: str
    tags: list[str] = field(default_factory=list)
    alive_self: int | None = None   # 击杀后己方存活
    alive_enemy: int | None = None  # 击杀后敌方存活
    seq: int = 0
    victim_steamid: str = ""
    video_sec: float | None = None


def is_target(name, steamid, want: str) -> bool:
    return str(steamid) == want or (not want.isdigit() and str(name or "").casefold() == want.casefold())


def to_bool(v) -> bool:
    try:
        return bool(v) and str(v).lower() not in ("false", "0", "nan", "none")
    except Exception:
        return False


def parse_anchors(raw: list[str]) -> list[tuple[int, float]]:
    out = []
    for a in raw:
        t, s = a.split(":")
        out.append((int(t), float(s)))
    return sorted(out)


def to_video_sec(tick: int, anchors, tickrate: int) -> float | None:
    before = [a for a in anchors if a[0] <= tick]
    if not before:
        return None
    t0, v0 = before[-1]
    return round(v0 + (tick - t0) / tickrate, 3)


def build_nodes(deaths, rounds_end, freeze_end, want: str, tickrate: int, anchors):
    """deaths/rounds_end/freeze_end 是 pandas DataFrame（demoparser2.parse_event 的输出）。"""
    deaths = deaths.sort_values("tick", kind="stable").reset_index(drop=True) if len(deaths) else deaths
    freeze_ticks = sorted(int(t) for t in freeze_end["tick"]) if len(freeze_end) else []
    end_rows = rounds_end.sort_values("tick").to_dict("records") if len(rounds_end) else []

    def round_of(tick: int) -> int:
        return sum(1 for t in freeze_ticks if t <= tick)  # 第几回合（从 1 开始），0 表示热身/开局前

    def round_winner(rnd: int):
        if rnd <= 0 or not freeze_ticks:
            return None
        start = freeze_ticks[rnd - 1]
        for r in end_rows:
            if r["tick"] >= start:
                w = r.get("winner")
                return TEAM_NAME.get(w, w) if not isinstance(w, str) else w
        return None

    my_team = None
    team_by_round: dict[int, int] = {}
    alive: dict[int, dict[int, int]] = {}  # round -> {team_num: 存活数}
    kills: list[Kill] = []
    for row in deaths.to_dict("records"):
        tick = int(row["tick"])
        rnd = int(row["round"]) if "round" in row else round_of(tick)
        a = alive.setdefault(rnd, {2: 5, 3: 5})
        vteam = row.get("user_team_num")
        if vteam in a:
            a[vteam] = max(0, a[vteam] - 1)
        if not is_target(row.get("attacker_name"), row.get("attacker_steamid"), want):
            continue
        ateam = row.get("attacker_team_num")
        if ateam == vteam or str(row.get("user_steamid")) == want:  # 误伤队友不算
            continue
        my_team = ateam if ateam in (2, 3) else my_team
        team_by_round[rnd] = ateam  # 半场会换边，胜负要按当回合的阵营算
        tags = [label for k, label in SPECIAL_FLAGS.items() if to_bool(row.get(k))]
        weapon = str(row.get("weapon") or "")
        for key, label in SPECIAL_WEAPONS.items():
            if key in weapon:
                tags.append(label)
        enemy = 3 if ateam == 2 else 2
        kills.append(Kill(
            tick=tick, round=rnd, demo_sec=round(tick / tickrate, 3),
            victim=str(row.get("user_name") or "").strip(), weapon=weapon, tags=tags,
            seq=int(row.get("seq", 0)), victim_steamid=str(row.get("user_steamid") or ""),
            alive_self=a.get(ateam), alive_enemy=a.get(enemy),
            video_sec=to_video_sec(tick, anchors, tickrate),
        ))

    # 多杀分组：同回合、相邻间隔 < MULTI_KILL_GAP_SEC
    groups: list[list[Kill]] = []
    for k in kills:
        if groups and groups[-1][-1].round == k.round and (k.tick - groups[-1][-1].tick) / tickrate < MULTI_KILL_GAP_SEC:
            groups[-1].append(k)
        else:
            groups.append([k])

    # 回合级高光：总击杀数、残局（1vN）、胜负
    rounds = {}
    for k in kills:
        r = rounds.setdefault(k.round, {"round": k.round, "kills": 0, "clutch_vs": None})
        r["kills"] += 1
    for rnd, r in rounds.items():
        # 残局：目标玩家某次击杀前己方只剩自己 -> 回推当时面对几个人
        for k in (x for x in kills if x.round == rnd):
            if k.alive_self == 1:
                vs = (k.alive_enemy or 0) + 1  # 这次击杀之前敌方人数
                r["clutch_vs"] = max(r["clutch_vs"] or 0, vs)
                break
        win = round_winner(rnd)
        side = TEAM_NAME.get(team_by_round.get(rnd))
        r["side"] = side
        r["won"] = (win == side) if win and side else None
        r["label"] = (f"{r['kills']}K" if r["kills"] >= 2 else "") + (
            f" 1v{r['clutch_vs']}{'成功' if r['won'] else ('失败' if r['won'] is False else '')}" if r["clutch_vs"] else "")
        r["label"] = r["label"].strip()

    nodes = []
    for g in groups:
        n = len(g)
        for i, k in enumerate(g):
            d = asdict(k)
            d["streak_index"] = i + 1      # 这波里的第几杀
            d["streak_size"] = n           # 这波一共几杀
            d["gap_prev_sec"] = round((k.tick - g[i - 1].tick) / tickrate, 3) if i else None
            # 给解说的强度 0~1：越到多杀后段、越是特殊击杀越高
            score = 0.35 + 0.15 * (i if n > 1 else 0) + 0.1 * len(k.tags)
            if k.alive_self == 1:
                score += 0.2
            d["intensity"] = round(min(score, 1.0), 2)
            nodes.append(d)
    return {"tickrate": tickrate, "player": want, "team": TEAM_NAME.get(my_team),
            "rounds": sorted(rounds.values(), key=lambda r: r["round"]), "kills": nodes}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("demo")
    ap.add_argument("--cache-dir", help="公共 Demo 解析缓存目录")
    ap.add_argument("--player", help="玩家名（不区分大小写）或 SteamID64")
    ap.add_argument("--tickrate", type=int, default=64)
    ap.add_argument("--anchor", action="append", default=[], metavar="TICK:VIDEO_SEC")
    ap.add_argument("-o", "--out", default="nodes.json")
    ap.add_argument("--list-players", action="store_true", help="只列出 demo 里的玩家后退出")
    args = ap.parse_args(argv)

    import pandas as pd
    if not args.list_players and not args.player:
        ap.error("请指定 --player 或 --list-players")
    if args.tickrate <= 0:
        ap.error("--tickrate 必须大于零")
    if not args.list_players and Path(args.demo).resolve() == Path(args.out).resolve():
        ap.error("输出路径不能覆盖原始 Demo")
    core = load_core(args.demo, args.cache_dir)
    if args.list_players:
        for pl in core["players"]:
            print(pl["name"], pl["player_id"])
        return 0
    player = resolve_player(core["players"], args.player)
    rounds = core["rounds"]
    names = {p["steamid"]: p["name"] for p in core["players"] if p["steamid"] and p["name"]}
    deaths = pd.DataFrame.from_records(core["deaths"])
    if not deaths.empty:
        deaths["user_name"] = [names.get(r["user_steamid"]) or r.get("user_name") or r["user_steamid"]
                               for r in core["deaths"]]
    ends = pd.DataFrame([{"tick": r["end_tick"], "winner": r["winner_side"]} for r in rounds])
    freezes = pd.DataFrame({"tick": [r["freeze_end_tick"] for r in rounds]})
    result = build_nodes(deaths, ends, freezes, player["steamid"], args.tickrate, parse_anchors(args.anchor))
    result.update(player=args.player, player_steamid=player["steamid"], parse_record=core["parse_record"])
    if not result["kills"]:
        print(f"没找到 {args.player} 的击杀，先用 --list-players 看看名字", file=sys.stderr)
        return 1
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    for r in result["rounds"]:
        if r["label"]:
            print(f"第 {r['round']} 回合：{r['label']}")
    print(f"共 {len(result['kills'])} 个击杀节点 -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
