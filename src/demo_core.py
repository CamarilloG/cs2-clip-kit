"""复盘与高光共用的正式回合、玩家及击杀事件。缓存中不含目标玩家或展示设置。"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import tempfile
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path
from uuid import uuid4

import pandas as pd
from demoparser2 import DemoParser
from filelock import FileLock

PROTOCOL = "1"
PARSER = f"demoparser2-{version('demoparser2')}"
PARAM_VERSION = "1"
PARAMS = {
    "death_fields": ["X", "Y", "Z", "pitch", "yaw", "velocity_X", "velocity_Y",
                     "last_place_name", "team_num", "active_weapon_name", "health"],
    "tickrate": 64, "last_round_tail_sec": 7, "regulation_rounds": 24,
}
DEFAULT_CACHE = Path(__file__).resolve().parents[1] / "outputs" / ".demo-cache"


def _encode(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"),
                      sort_keys=True).encode("utf-8")


def _digest(value) -> str:
    return hashlib.sha256(_encode(value)).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _write(path: Path, data: dict) -> None:
    raw = _encode(data)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, suffix=".part") as f:
        tmp = Path(f.name)
        try:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def _rows(frame: pd.DataFrame) -> list[dict]:
    # 转成标准 JSON，不将空名字变成字符串 "nan"，不将 SteamID64 转成浮点。
    return frame.astype(object).where(frame.notna(), None).to_dict("records")


def _sid(value) -> str:
    s = str(value).strip()
    return s if s.isdigit() and int(s) > 0 else ""


def _players(info, deaths):
    people = {}
    for slot, row in enumerate(info):
        sid = _sid(row.get("steamid"))
        name = str(row.get("name") or "")
        key = sid or f"local-{slot}"
        people[key] = {"player_id": key, "steamid": sid, "name": name.strip(), "raw_name": name,
                       "team_number": int(row.get("team_number") or 0)}
    for event in deaths:
        for role in ("user", "attacker", "assister"):
            sid = event[role + "_steamid"]
            if sid and sid not in people:
                name = str(event.get(role + "_name") or "")
                people[sid] = {"player_id": sid, "steamid": sid, "name": name.strip(),
                               "raw_name": name, "team_number": int(event.get(role + "_team_num") or 0)}
    return list(people.values())


def resolve_player(players, query: str) -> dict:
    q = str(query or "").strip().casefold()
    if not q:
        raise ValueError("请指定玩家名或 SteamID64")
    for row in players:
        if row["steamid"] == q:
            return row
    exact = [r for r in players if r["name"].casefold() == q]
    matches = exact or [r for r in players if q in r["name"].casefold()]
    if not matches:
        raise ValueError("未找到玩家，请先用 --list-players 查看名单")
    if len(matches) != 1:
        raise ValueError("匹配到多个玩家，请指定 SteamID64")
    if not matches[0]["steamid"]:
        raise ValueError("该玩家没有稳定的 SteamID64，无法可靠关联对局事件")
    return matches[0]


def _rounds(freezes, ends, announcements, starts, buys):
    """按正式冻结结束划窗。重新开赛时淘汰之前的热身、拼刀和已重置的回合。"""
    fe = {int(r["tick"]): r for r in freezes}
    announced = sorted(set(announcements))
    reset = None
    for tick in announced:
        first = next((fe[t] for t in sorted(fe) if t >= tick and not fe[t].get("is_warmup_period")), None)
        if first and (reset is None or first.get("total_rounds_played") == 0):
            reset = tick
    winners = {"2": "T", "T": "T", "TERRORIST": "T", "3": "CT", "CT": "CT", "COUNTERTERRORIST": "CT"}
    ends = sorted(ends, key=lambda r: r["tick"])
    starts, buys = sorted(starts), sorted(buys)
    ticks = sorted(fe)
    rounds, excluded = [], []
    rate = PARAMS["tickrate"]
    for index, tick in enumerate(ticks):
        next_freeze = ticks[index + 1] if index + 1 < len(ticks) else None
        reason = None
        if fe[tick].get("is_warmup_period"):
            reason = "warmup"
        elif reset is not None and tick < reset:
            reason = "before_restart"
        result = next((r for r in ends if tick < r["tick"] and
                       (next_freeze is None or r["tick"] < next_freeze) and
                       str(r.get("winner")).upper() in winners), None)
        if reason or not result:
            excluded.append({"freeze_end_tick": tick, "reason": reason or "unfinished"})
            continue
        end = int(result["tick"])
        buy = next((b for b in buys if tick <= b <= min(end, tick + 25 * rate)), min(end - 1, tick + 12 * rate))
        start = max((s for s in starts if s <= tick and (not index or s > ticks[index - 1])), default=None)
        number = len(rounds) + 1
        rounds.append({
            "round": number, "start_tick": start, "freeze_end_tick": tick,
            "buy_snapshot_tick": buy, "end_tick": end,
            "window_end_tick": next_freeze or end + PARAMS["last_round_tail_sec"] * rate,
            "winner_side": winners[str(result["winner"]).upper()],
            "win_reason": str(result.get("reason") or ""),
            "overtime": number > PARAMS["regulation_rounds"],
        })
    if not rounds:
        raise ValueError("Demo 缺少完整的正式回合，无法生成公共解析结果")
    return rounds, excluded


def _safe_event(parser: DemoParser, name: str, **kwargs) -> pd.DataFrame:
    """读取可选事件；demoparser2 在事件缺失时可能返回空 list 或抛 AttributeError。"""
    try:
        df = parser.parse_event(name, **kwargs)
    except AttributeError:
        return pd.DataFrame()
    return df if isinstance(df, pd.DataFrame) else pd.DataFrame()


def _extract(path: Path) -> dict:
    parser = DemoParser(str(path))
    header = parser.parse_header() or {}

    def ticks(name):
        df = _safe_event(parser, name)
        if df.empty or "tick" not in df.columns:
            return []
        return [int(r["tick"]) for r in _rows(df) if r.get("tick") is not None]

    freeze_df = _safe_event(parser, "round_freeze_end", other=["total_rounds_played", "is_warmup_period"])
    end_df = _safe_event(parser, "round_end")
    rounds, excluded = _rounds(
        _rows(freeze_df),
        _rows(end_df), ticks("round_announce_match_start"),
        ticks("round_start"), ticks("buytime_ended"),
    )
    deaths = []
    raw = _safe_event(parser, "player_death", player=PARAMS["death_fields"])
    if not raw.empty and not {"tick", "attacker_steamid", "user_steamid"} <= set(raw):
        raise ValueError("Demo 击杀事件缺少必要字段")
    for row in sorted(_rows(raw), key=lambda r: r["tick"]):
        tick = int(row["tick"])
        bound = next((r for r in rounds if r["freeze_end_tick"] <= tick < r["window_end_tick"]), None)
        if bound is None:
            continue
        for role in ("attacker", "user", "assister"):
            key = role + "_steamid"
            row[key] = _sid(row.get(key))
        if (tick > bound["end_tick"] and row["attacker_steamid"] == row["user_steamid"]
                and str(row.get("weapon") or "").lower() in ("", "world", "worldent", "trigger_hurt", "unknown")):
            continue
        row["round"] = bound["round"]
        row["seq"] = deaths[-1]["seq"] + 1 if deaths and deaths[-1]["tick"] == tick else 0
        deaths.append(row)
    players = _players(_rows(parser.parse_player_info()), deaths)
    if not players:
        raise ValueError("Demo 中未识别到玩家")
    return {"match": {"map_name": str(header.get("map_name") or "unknown"),
                      "server_name": str(header.get("server_name") or ""), "map_index": 1},
            "players": players, "rounds": rounds, "excluded": excluded, "deaths": deaths}


def _read(path: Path, key: dict):
    try:
        entry = json.loads(path.read_bytes())
        record = entry["record"]
        payload = entry["data"]
        if (record["status"] == "ok" and record["key"] == key and record["parse_id"]
                and record["output_sha256"] == _digest(payload)
                and payload["rounds"] and payload["players"] and "deaths" in payload and "match" in payload):
            return entry
    except (FileNotFoundError, ValueError, TypeError, KeyError, UnicodeError):
        pass
    return None


def load_core(demo: str | Path, cache_dir=None) -> dict:
    """读取原始 .dem。每个缓存键独立加进程锁，不同对局可并行。"""
    path = Path(demo).resolve(strict=True)
    stat = path.stat()
    def check_source():
        latest = path.stat()
        if (latest.st_size, latest.st_mtime_ns, latest.st_ino) != (stat.st_size, stat.st_mtime_ns, stat.st_ino):
            raise OSError("解析期间 Demo 已改变，请重新读取")

    with path.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    key = {"demo_sha256": digest, "protocol": PROTOCOL, "parser": PARSER,
           "params_version": PARAM_VERSION, "params_sha256": _digest(PARAMS)}
    base = Path(cache_dir or os.environ.get("CS_DEMO_CACHE_DIR") or DEFAULT_CACHE) / digest
    folder = base / PROTOCOL / PARSER / (PARAM_VERSION + "-" + key["params_sha256"])
    folder.mkdir(parents=True, exist_ok=True)
    cache = folder / "core.json"
    with FileLock(str(folder / "parse.lock"), timeout=180):
        check_source()
        entry = _read(cache, key)
        hit = entry is not None
        if not hit:
            record = {"key": key, "parse_id": uuid4().hex, "started_at": _now(), "machine": platform.node()}
            try:
                data = _extract(path)
                check_source()
                record.update(status="ok", output_sha256=_digest(data), finished_at=_now())
                entry = {"record": record, "data": data}
                _write(cache, entry)
            except Exception as exc:
                record.update(status="error", error=type(exc).__name__, finished_at=_now())
                _write(folder / ("error-" + record["parse_id"] + ".json"), record)
                raise
        source = {"demo_sha256": digest, "filename": path.name, "bytes": stat.st_size, "kind": "local"}
        source_id = _digest({**source, "path": str(path)})
        src = base / ("source-" + source_id + ".json")
        if not src.exists():
            _write(src, {**source, "source_id": source_id, "first_seen_at": _now()})
    # 对外报告不写入本机名、绝对路径及缓存内部错误信息。
    public = {k: entry["record"][k] for k in ("key", "parse_id", "output_sha256", "status")}
    return {**entry["data"], "parse_record": {**public, "cache_hit": hit, "source_id": source_id}}
