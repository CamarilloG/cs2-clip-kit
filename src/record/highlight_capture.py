"""录制和复用本地 Demo 的第一人称主录及可选的对手回看。"""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import subprocess
import sys

import _paths
from demo_core import load_core
from highlight_plan import HZ, player_kills
from highlight_qc import inspect_take, validate_take
from highlight_timeline import FPS


def new_path(root, name):
    path = root / name
    if path.exists():
        path = root / f"{path.stem}-{datetime.now():%Y%m%d-%H%M%S-%f}{path.suffix}"
    return path


def _run(dest, match, candidate, ticks=None):
    cmd = [sys.executable, "-u", _paths.script("hlae_record.py"), match["demo"], match["sid"],
           str(dest), "--round", str(candidate["round"]), "--cam-mode", "pov", "--fps", str(FPS),
           "--clean-hud", "--no-depth", "--players-matte"]
    if ticks:
        cmd += ["--tick-range", *map(str, ticks)]
    subprocess.run(cmd, cwd=_paths.ROOT, check=True)


def _range(candidate):
    c = candidate
    lo = max(c["freeze_end_tick"], min(c["spans"][0][0] - HZ, c["kills"][0]["tick"] - 4 * HZ))
    hi = min(c["window_end_tick"] - 1, c["end_tick"] + 2 * HZ,
             max(c["kills"][-1]["tick"] + 3 * HZ, c["spans"][-1][1] + 24))
    return lo, hi


def _recording(root, key, match, candidate, interval, *, force=False, reuse_only=False):
    pool = root / "recordings"
    folders = sorted([p for p in pool.glob(f"{key}*/record_meta.json")
                      if p.parent.name == key or p.parent.name.startswith(key + "-")],
                     key=lambda p: p.stat().st_mtime_ns, reverse=True)
    if not force:
        for path in folders:
            try:
                meta = json.loads(path.read_bytes())
                validate_take(meta, candidate, match)
                if all(Path(meta["streams"][k]).is_file() for k in ("beauty", "audio")):
                    return path.parent
            except (KeyError, ValueError, OSError) as err:
                print(f"保留并跳过旧录制 {path.parent.name}，{err}")
    if reuse_only:
        raise FileNotFoundError(f"{key} 没有覆盖所有事件的连续第一人称主录")
    folder = new_path(pool, key)
    _run(folder, match, candidate, interval)
    return folder


def main_take(root, key, match, candidate, **opts):
    folder = _recording(root, key, match, candidate, _range(candidate), **opts)
    return inspect_take(folder, candidate, match, root / "qc")


def reverse_take(root, key, match, candidate, index, **opts):
    """从原始死亡事件校对实际对手，不猜测画面中的人物身份。"""
    if not 1 <= index <= len(candidate["kills"]):
        raise ValueError(f"{key} 没有第 {index} 次击杀")
    k = candidate["kills"][index-1]
    core = load_core(match["demo"])
    rows = [d for d in core["deaths"] if d["round"] == candidate["round"]]
    event = next(d for d in rows if (d["tick"], d["seq"]) == (k["tick"], k["seq"])
                 and d["attacker_steamid"] == match["sid"])
    sid = event["user_steamid"]
    start = max(candidate["freeze_end_tick"], k["tick"] - 5*HZ)
    stop = min(candidate["window_end_tick"] - 1, candidate["end_tick"] + HZ, k["tick"] + 32)
    kills = [d for d in player_kills(rows, sid) if start <= d["tick"] < stop
             and d["tick"] <= candidate["end_tick"]]
    target = dict(match, sid=sid)
    view = dict(round=candidate["round"], spans=[[start, stop]], kills=kills)
    alt = f"{key}_k{index}"
    folder = _recording(root, alt, target, view, (start, stop), **opts)
    return inspect_take(folder, view, target, root / "qc")
