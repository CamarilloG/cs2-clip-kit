"""对主录和备选机位做离线检查。始终能追溯到原始画面，不改写录像。"""
from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import subprocess
from pathlib import Path

import numpy as np

FFMPEG = os.environ.get("FFMPEG_BIN") or shutil.which("ffmpeg") or "ffmpeg"
FFPROBE = os.environ.get("FFPROBE_BIN") or shutil.which("ffprobe") or "ffprobe"
RATE, W, H = 12, 320, 180


def probe(path):
    raw = subprocess.check_output([FFPROBE, "-v", "error", "-show_entries",
                                   "stream=codec_type,width,height,duration,r_frame_rate,nb_frames:format=duration",
                                   "-of", "json", str(path)])
    streams = json.loads(raw)
    info = {s["codec_type"]: s for s in streams["streams"]}
    return {"duration": float(streams["format"]["duration"]), **info}


def _sample(path: str, rate=RATE):
    raw = subprocess.check_output([
        FFMPEG, "-nostdin", "-v", "error", "-xerror", "-threads", "3", "-i", path,
        "-filter_threads", "2", "-vf", f"fps={rate},scale={W}:{H}:flags=area,format=gray",
        "-an", "-f", "rawvideo", "-",
    ])
    return np.frombuffer(raw, np.uint8).reshape((-1, H, W))


def measure(streams: dict) -> dict:
    """保留逐帧诊断量，不在内存中长期保留视频。"""
    y = _sample(streams["beauty"])
    if len(y) < 2:
        raise ValueError("画面过短")
    center = y[:, H//4:3*H//4, W//4:3*W//4]
    diff = np.abs(np.diff(center.astype(np.int16), axis=0)).mean((1, 2))
    info = {
        "luma": center.mean((1, 2)), "contrast": center.std((1, 2)),
        "black": (y <= 6).mean((1, 2)), "white": (y >= 248).mean((1, 2)),
        "lower_band": (y[:, 2*H//3:] <= 12).mean(2).max(1),
        "motion": np.r_[diff, diff[-1]],
    }
    del y, center
    if streams.get("players"):
        mat = _sample(streams["players"])
        if abs(len(mat) - len(diff) - 1) > 1:
            raise ValueError("人物流与主画面长度不符")
        # HLAE 黑底人物流不区分身份，仅用于保留可见区域，绝不用于标注敌我。
        cols = (mat > 22).sum(1) >= 2
        info["left"] = np.where(cols.any(1), np.argmax(cols, 1) / W, 1.)
        info["right"] = np.where(cols.any(1), 1 - np.argmax(cols[:, ::-1], 1) / W, 0.)
        info["person"] = (mat > 22).mean((1, 2))
        del mat
    if streams.get("depth"):
        depth = _sample(streams["depth"])
        info["near"] = (depth < 6).mean((1, 2))
        info["far"] = (depth >= 250).mean((1, 2))
        info["floor_gap"] = (depth[:, -H//10:] >= 100).mean((1, 2))
    return info


def _range(data, start, end):
    a, b = max(0, math.floor(start * RATE)), max(1, math.ceil(end * RATE))
    return {k: arr[a:b] for k, arr in data.items()}


def _longest(mask):
    edges = np.flatnonzero(np.diff(np.r_[False, mask, False].astype(int)))
    return max(edges[1::2] - edges[::2], default=0) / RATE


def check_shot(data, start, end, kind):
    """独立审核每个备选镜头。命中风险即回退，未命中仍须人工确认后才能入镜。"""
    d = _range(data, start, end)
    if len(d["luma"]) == 0:
        return dict(reasons=["无画面"], status="reject")
    black, white = float(d["black"].max()), float(d["white"].max())
    dark = float(np.percentile(d["luma"], 10))
    frozen = _longest(d["motion"] < .35)
    near = float(d.get("near", np.array([0.])).max(initial=0.))
    far = float(d.get("far", np.array([0.])).max(initial=0.))
    people = d.get("person")
    coverage = float((people > .00025).mean()) if people is not None and len(people) else None
    reasons = []
    if frozen >= .65:
        reasons.append("疑似定帧")
    if black > .25 or dark < 18:
        reasons.append("大面积暗区")
    if white > .42 and (kind != "pov" or _longest(d["white"] > .42) >= .5):
        reasons.append("大面积亮区")
    if kind != "pov":
        # 下沿在大片近黑几何体后突然掉到远平面，典型为低机位穿过地面。
        if "floor_gap" in d:
            n = min(len(d["lower_band"]), len(d["floor_gap"]))
            if np.any((d["lower_band"][:n] > .23) & (d["floor_gap"][:n] > .20)):
                reasons.append("疑似穿地")
        if near > .42:
            reasons.append("近景遮挡")
        if far > .50:
            reasons.append("远平面占比异常")
        if coverage is None or coverage < .55:
            reasons.append("人物覆盖不足")
    return dict(status="reject" if reasons else ("pass" if kind == "pov" else "review"), reasons=reasons,
                black=round(black, 4), white=round(white, 4), dark=round(dark, 1),
                near=round(near, 4), far=round(far, 4), coverage=coverage, frozen_sec=round(frozen, 3))


def alternate_shots(folder: Path, candidate: dict, match: dict, cache=None) -> list[dict]:
    """实验机位只能作为回看，首遍及所有拒用镜头均由原速第一人称覆盖。"""
    meta = json.loads((folder / "record_meta.json").read_bytes())
    plan = meta["plan"]
    timeline = json.loads((folder / "hud_timeline.json").read_bytes())
    if Path(plan["demo"]).resolve() != Path(match["demo"]).resolve() or (
            "demo_sha256" in plan and plan["demo_sha256"] != match["sha256"]):
        raise ValueError("备选镜头场次不符")
    if plan["round"] != candidate["round"] or str(plan["player_steamid"]) != match["sid"]:
        raise ValueError("备选镜头回合或玩家不一致")
    if not plan["kills"] or not {k["tick"] for k in plan["kills"]} <= {k["tick"] for k in candidate["kills"]}:
        raise ValueError("备选镜头事件与本场不符")
    data = cached_measure(meta["streams"], cache)
    return [dict(**s, **check_shot(data, s["t_start"], s["t_end"], s["kind"]))
            for s in timeline["shots"] if s["kind"] != "pov"]


def vertical_crop(data, start, end):
    """按整段可见人物并集决定构图，固定裁切避免抖动。无可靠信号时保留全景。"""
    d = _range(data, start, end)
    full = {"x": 0., "width": 1., "mode": "全景"}
    if "left" not in d or not len(d["left"]):
        return full
    detected = (d["right"] > d["left"])
    if detected.mean() < .05 or np.max(d["person"]) > .38:
        return full
    left, right = float(d["left"].min()), float(d["right"].max())
    # 保证中心和所有可见角色都在画面中。过宽时宁可缩小画面，不裁人。
    lo, hi = max(0., min(.34, left - .055)), min(1., max(.66, right + .055))
    # 让准星始终处于中间三分之一。靠边的人物不能把主视区推到画面边缘。
    width = max(.425, hi - lo, (.5 - lo) * 1.5, (hi - .5) * 1.5)
    if width > .84:
        return full
    x = max(0., min(1 - width, min(lo, max(.5 - width / 2, hi - width))))
    return {"x": round(x, 6), "width": round(width, 6), "mode": "主体保护"}


def cached_measure(streams: dict, cache: Path | None = None) -> dict:
    if cache is None:
        return measure(streams)
    key = [RATE, W, H, 2]
    for k in ("beauty", "players", "depth"):
        if streams.get(k):
            path = Path(streams[k]).resolve()
            stat = path.stat()
            key.append((k, str(path), stat.st_size, stat.st_mtime_ns))
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / (hashlib.sha256(json.dumps(key).encode()).hexdigest() + ".npz")
    if path.is_file():
        with np.load(path, allow_pickle=False) as cached:
            return dict(cached)
    data = measure(streams)
    tmp = path.with_suffix(f".{os.getpid()}.npz")
    np.savez_compressed(tmp, **data)
    tmp.replace(path)
    return data


def validate_take(meta: dict, candidate: dict, match: dict) -> None:
    p = meta["plan"]
    if (p.get("demo_sha256") != match["sha256"] or p.get("player_steamid") != match["sid"]
            or p["round"] != candidate["round"] or p["map_name"] != match["map"]):
        raise ValueError("第一人称录像与场次、玩家或回合不符")
    if p["tickrate"] != 64 or meta["fps"] != 60 or meta["aspect"] != "16:9":
        raise ValueError("需要 64 tick 的 Demo 和 16:9、60 fps 的连续第一人称录像")
    if meta.get("sky_preset", "day") != "day" or not meta.get("clean_hud", True):
        raise ValueError("首遍需要日间原画、无原生 HUD")
    shots = p["shots"]
    if (len(shots) != 1 or shots[0]["kind"] != "pov" or shots[0]["timescale"] != 1
            or shots[0]["start_tick"] != p["start_tick"] or shots[0]["end_tick"] != p["end_tick"]
            or p["kill_fx"]["fov_punch_enabled"] or p["kill_fx"]["kill_roll_deg"]
            or p["kill_fx"]["dutch_breath_deg"]):
        raise ValueError("首遍不接受混剪、变速、推拉或倾斜镜头")
    if not all(p["start_tick"] <= a < b <= p["end_tick"] for a, b in candidate["spans"]):
        raise ValueError("第一人称未覆盖所有保留区间")
    if ([(k["tick"], k["seq"]) for k in p["kills"]] !=
            [(k["tick"], k["seq"]) for k in candidate["kills"]]):
        raise ValueError("录像事件不完整或次序不一致")


def inspect_take(folder: Path, candidate: dict, match: dict, cache=None):
    """验证主录完整性。第一人称本身异常时停止出片，避免用次级机位掩盖缺失。"""
    meta = json.loads((folder / "record_meta.json").read_bytes())
    validate_take(meta, candidate, match)
    p = meta["plan"]
    streams = meta["streams"]
    v, a = probe(streams["beauty"]), probe(streams["audio"])
    n = int(v["video"]["nb_frames"])
    length = n / meta["fps"]
    expected = (p["end_tick"] - p["start_tick"]) / p["tickrate"]
    if ("audio" not in a or abs(length - expected) > .25 or abs(a["duration"] - length) > .05
            or v["video"]["r_frame_rate"] != "60/1" or abs(v["duration"] - length) > .02
            or (v["video"]["width"], v["video"]["height"]) != (1920, 1080)):
        raise ValueError(f"{folder.name} 主录规格、时间或音画对齐异常")
    data = cached_measure(streams, cache)
    if abs(len(data["luma"]) / RATE - length) > .15:
        raise ValueError(f"{folder.name} 录像帧不完整")
    return {"frames": n, "tick0": p["start_tick"], "tick1": p["end_tick"],
            "beauty": streams["beauty"], "audio": streams["audio"], "metrics": data}
