"""只读筛选 CS2 多杀回合。输入本地场景表、demo_core 缓存目录、core.json 或 .dem。"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import json
import math
from pathlib import Path
import re
import sys

HZ = 64


def digest(data):
    text = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()


def records(path, repo=None, cache=None):
    if path.suffix.lower() == ".dem":
        if not repo or not (repo/"src/demo_core.py").is_file():
            raise ValueError("解析 .dem 需要 --repo 指向含 src/demo_core.py 的工程")
        sys.path.insert(0, str((repo/"src").resolve()))
        from demo_core import load_core
        doc = load_core(path, cache_dir=cache)
        sha = doc["parse_record"]["key"]["demo_sha256"]
        demo = str(path.resolve())
    else:
        obj = json.loads(path.read_bytes())
        if isinstance(obj, list):
            for scene in obj:
                demo = scene.get("demo")
                if demo:
                    demo = str((path.parent/demo).resolve())
                yield scene["hash"], scene["map"], scene["window"], scene["kills"], demo
            return
        meta, doc = obj["record"], obj["data"]
        if meta["status"] != "ok" or digest(doc) != meta["output_sha256"]:
            raise ValueError(f"解析缓存未通过校验 {path.name}")
        sha, demo = meta["key"]["demo_sha256"], None
    by_round = defaultdict(list)
    for event in doc["deaths"]:
        by_round[event["round"]].append(event)
    for row in doc["rounds"]:
        yield sha, doc["match"]["map_name"], row, by_round[row["round"]], demo


def grouped(sha, map_name, window, deaths, demo):
    if not re.fullmatch(r"[a-f0-9A-F]{64}", sha):
        raise ValueError("比赛缺少可追溯散列")
    players = defaultdict(dict)
    start, end = window["start_tick"], window["end_tick"]
    for e in deaths:
        sid = str(e.get("attacker_steamid") or "")
        team = e.get("attacker_team_num")
        if (not sid.isdigit() or not int(sid) or e.get("round") != window["round"]
                or not start <= e["tick"] <= end or team not in (2, 3)
                or e.get("user_team_num") != 5-team or str(e.get("user_steamid")) == sid):
            continue
        # 同一 tick 的不同受害者必须保留。解析缓存重读或同一事件重复时去重。
        victim = str(e.get("user_steamid") or "")
        if victim in ("", "0"):
            victim = (e.get("user_name"), e.get("seq"))
        k = e["tick"], victim
        if k in players[sid] and players[sid][k] != e:
            raise ValueError("同一击杀存在两个不同版本")
        players[sid][k] = e
    for sid, values in players.items():
        events = sorted(values.values(), key=lambda e: (e["tick"], e.get("seq", 0)))
        first = events[0]
        ticks = [e["tick"] for e in events]
        team = "T" if first["attacker_team_num"] == 2 else "CT"
        winner = window.get("winner_side")
        hs = [bool(e["headshot"]) for e in events]
        name = first.get("attacker_name") or ""
        key = digest([sha.lower(), window["round"], sid])
        row = dict(id=key[:20], map=map_name, player=name.strip(), round=window["round"],
                   kills=len(events), hs=sum(hs), count_at_tick=max(Counter(ticks).values()),
                   seconds=(ticks[-1]-ticks[0])/HZ, ticks=ticks, headshots=hs,
                   others=[str(e.get("user_name") or "") for e in events],
                   side=first["attacker_team_num"],
                   won=team == winner if winner in ("T", "CT") else None,
                   demo_sha256=sha.lower(), start_tick=max(start, ticks[0]-3*HZ),
                   end_tick=min(window.get("window_end_tick") or end+1, ticks[-1]+2*HZ))
        yield row, demo


def catalogue(paths, repo=None, cache=None):
    seen, demos = {}, {}
    sources = []
    for path in paths:
        if path.is_dir():
            members = sorted(path.rglob("core.json"))
            if not members:
                raise ValueError(f"找不到 core.json {path}")
            sources.extend(members)
        elif path.suffix.lower() in (".dem", ".json"):
            sources.append(path)
        else:
            raise ValueError("只接受明确指定的回放、解析缓存或场景表")
    for file in sources:
        for data in records(file, repo, cache):
            for row, demo in grouped(*data):
                prev = seen.get(row["id"])
                if prev and prev != row:
                    raise ValueError(f"同一回合信息不一致，请分别输入各版本 {row['id']}")
                seen[row["id"]] = row
                if demo:
                    demos.setdefault(row["id"], demo)
    return list(seen.values()), demos


def matches(row, args):
    return (row["kills"] >= args.min_kills and row["hs"] >= args.min_hs and
            (not args.same_tick or row["count_at_tick"] > 1) and
            (not args.wins_only or row["won"] is True) and
            (not args.map or args.map.casefold().removeprefix("de_")
             == row["map"].casefold().removeprefix("de_")) and
            (not args.player or row["player"].casefold() == args.player.strip().casefold()) and
            (args.round is None or args.round == row["round"]) and
            (args.max_seconds is None or row["seconds"] <= args.max_seconds))


def manifest(rows, demos):
    result = []
    verified = {}
    for item in rows:
        if item["id"] not in demos:
            raise ValueError("缓存不含本机回放路径。导出录制计划请同时提供原始 .dem 或带路径的场景表")
        path = Path(demos[item["id"]]).resolve(strict=True)
        if path.suffix.lower() != ".dem" or not item["player"]:
            raise ValueError("需要有效回放路径和游戏内显示名")
        if path not in verified:
            with path.open("rb") as f:
                verified[path] = hashlib.file_digest(f, "sha256").hexdigest()
        if verified[path] != item["demo_sha256"]:
            raise ValueError("回放与场景记录不一致")
        a, b = item["start_tick"], item["end_tick"]
        if not (0 < a <= item["ticks"][0] <= item["ticks"][-1] < b and b-a <= 90*HZ):
            raise ValueError("该回合超出一次录制的范围，请拆分并保留决胜段")
        result.append(dict(id="hl_"+item["id"]+"_pov", demo=str(path),
                           demo_sha256=item["demo_sha256"], map_name=item["map"], tickrate=HZ,
                           fps=120, depth=False, pov_names=[item["player"]], start_tick=a, end_tick=b))
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("inputs", nargs="+", type=Path)
    p.add_argument("--output", type=Path, required=True, help="写到新建目录")
    p.add_argument("--repo", type=Path)
    p.add_argument("--cache", type=Path, help="仅解析 .dem 时使用，默认存放在输出目录的 cache 中")
    p.add_argument("--min-kills", type=int, default=2)
    p.add_argument("--min-hs", type=int, default=0)
    p.add_argument("--max-seconds", type=float)
    p.add_argument("--round", type=int)
    p.add_argument("--map")
    p.add_argument("--player", help="精确匹配显示名，忽略大小写")
    p.add_argument("--same-tick", action="store_true")
    p.add_argument("--wins-only", action="store_true")
    p.add_argument("--limit", type=int)
    p.add_argument("--pov", action="store_true", help="核对本地 Demo，另写录制计划，含本机路径，不启动游戏")
    args = p.parse_args()
    if (args.min_kills < 1 or args.min_hs < 0 or (args.limit is not None and args.limit < 1)
            or (args.max_seconds is not None and
                (not math.isfinite(args.max_seconds) or args.max_seconds < 0))):
        p.error("无效的筛选参数")
    args.output.mkdir(parents=True, exist_ok=False)
    rows, demos = catalogue(args.inputs, args.repo, args.cache or args.output/"cache")
    result = [r for r in rows if matches(r, args)]
    result.sort(key=lambda r: (-r["kills"], -r["count_at_tick"], -r["hs"], r["seconds"], r["id"]))
    take = result[:args.limit]
    selected = dict(total=len(rows), matched=len(result), selected=len(take), tickrate=HZ, rows=take)
    with (args.output/"shortlist.json").open("x", encoding="utf8") as f:
        json.dump(selected, f, indent=2, ensure_ascii=False)
    print("有效选手回合", len(rows), "符合条件", len(result), "列出", len(take))
    if args.pov and take:
        plans = manifest(take, demos)
        with (args.output/"pov.json").open("x", encoding="utf8") as f:
            json.dump(plans, f, indent=2, ensure_ascii=False)


if __name__ == "__main__":
    main()
