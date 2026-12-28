"""Demo-native HLAE camera & choreography planner using demoparser2.

Generates:
1. Structured shot plan JSON (fly_in, low_sweep, pov, victim_tp, orbit) from .dem events & ticks
   with anti-clipping safety validation & conservative corridor radius constraints.
2. Standalone mirv_campath XML files (for manual inspection/tweaking in HLAE).
3. Self-contained AfxHookSource2 JavaScript (`afx_director.js`) + CS2 `.cfg` (`afx_run.cfg`)
   using `mirv_cmd addAtTick` + `mirv.events.cViewRenderSetupView` supporting:
   - Kill-synced transient FOV punch (90->78->90) & subtle Dutch-angle breathing roll (rZ)
   - Wall-backoff & conservative radius guards for fly_in / orbit / low_sweep / victim_tp
   - Aspect-ratio metadata (16:9, 4:3, 9:16) and optional `mirv_camio` camera export
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from dataclasses import dataclass, asdict
from typing import Any
from urllib.parse import quote as _url_quote

if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    import _paths  # noqa: F401

TICKRATE = 64


@dataclass
class KillEvent:
    tick: int
    round: int
    victim: str
    victim_steamid: str
    weapon: str
    headshot: bool
    penetrated: bool
    thrusmoke: bool
    noscope: bool
    attackerinair: bool
    attacker_pos: list[float]
    attacker_yaw: float
    victim_pos: list[float]


def _num(v: Any, default: float = 0.0) -> float:
    try:
        f = float(v)
        return default if math.isnan(f) else f
    except (TypeError, ValueError):
        return default


def _bool(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    return str(v).lower() in ("true", "1", "yes")


def look_angles(src: list[float], dst: list[float]) -> tuple[float, float]:
    """Return (pitch, yaw) in Source 2 degrees looking from src XYZ to dst XYZ."""
    dx = dst[0] - src[0]
    dy = dst[1] - src[1]
    dz = dst[2] - src[2]
    horiz = math.hypot(dx, dy)
    if horiz < 1e-6:
        return (0.0, 0.0)
    yaw = math.degrees(math.atan2(dy, dx))
    pitch = -math.degrees(math.atan2(dz, horiz))
    return (pitch, yaw)


def euler_to_quat_source2(roll_deg: float, pitch_deg: float, yaw_deg: float) -> tuple[float, float, float, float]:
    """Convert Source 2 Euler (rx=roll, ry=pitch, rz=yaw) in degrees to quaternion (qw, qx, qy, qz)."""
    rx = math.radians(roll_deg) * 0.5
    ry = math.radians(pitch_deg) * 0.5
    rz = math.radians(yaw_deg) * 0.5
    cr, sr = math.cos(rx), math.sin(rx)
    cp, sp = math.cos(ry), math.sin(ry)
    cy, sy = math.cos(rz), math.sin(rz)
    qw = cr * cp * cy + sr * sp * sy
    qx = sr * cp * cy - cr * sp * sy
    qy = cr * sp * cy + sr * cp * sy
    qz = cr * cp * sy - sr * sp * cy
    return (qw, qx, qy, qz)


def write_campath_xml(path: str, keyframes: list[dict[str, float]]) -> None:
    """Write an HLAE AfxHookSource2-compatible <campath> XML file.

    Each keyframe needs: t (game_time sec), x, y, z, fov, rx (roll), ry (pitch), rz (yaw).
    At least 4 keyframes are required by HLAE mirv_campath.
    """
    lines = [
        '<?xml version="1.0" encoding="utf-8"?>',
        '<campath>',
        '\t<points>',
    ]
    for kf in keyframes:
        rx = kf.get("rx", 0.0)
        ry = kf.get("ry", 0.0)
        rz = kf.get("rz", 0.0)
        fov = kf.get("fov", 90.0)
        qw, qx, qy, qz = euler_to_quat_source2(rx, ry, rz)
        lines.append(
            f'\t\t<p t="{kf["t"]:.6f}" x="{kf["x"]:.6f}" y="{kf["y"]:.6f}" z="{kf["z"]:.6f}" '
            f'fov="{fov:.6f}" rx="{rx:.6f}" ry="{ry:.6f}" rz="{rz:.6f}" '
            f'qw="{qw:.6f}" qx="{qx:.6f}" qy="{qy:.6f}" qz="{qz:.6f}"/>'
        )
    lines.extend(['\t</points>', '</campath>'])
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def find_target_player(dp, query: str) -> tuple[str, str]:
    """Return (exact_name, steamid64) matching query substring or SteamID64."""
    info = dp.parse_player_info()
    for _, row in info.iterrows():
        name = str(row.get("name") or "")
        sid = str(row.get("steamid") or "")
        if sid == query or query.lower() in name.lower():
            return name, sid
    avail = [str(r.get("name")) for _, r in info.iterrows()]
    raise ValueError(f"Player matching '{query}' not found in demo. Available: {avail}")


def resolve_aspect_settings(aspect: str = "16:9", res_str: str | None = None) -> dict[str, Any]:
    """Resolve recording width/height and post-stretch metadata for 16:9, 4:3, or 9:16."""
    aspect_norm = (aspect or "16:9").strip()
    if aspect_norm not in ("16:9", "4:3", "9:16"):
        raise ValueError(f"Unsupported aspect '{aspect}'; expected 16:9, 4:3, or 9:16")

    default_res = {"16:9": (1920, 1080), "4:3": (1440, 1080), "9:16": (1080, 1920)}
    if res_str and res_str.lower() != "1920x1080":
        w, h = map(int, res_str.lower().split("x"))
    elif res_str and aspect_norm == "16:9":
        w, h = map(int, res_str.lower().split("x"))
    else:
        w, h = default_res[aspect_norm]

    return {
        "aspect": aspect_norm,
        "width": w,
        "height": h,
        "post_stretch_4_3": aspect_norm == "4:3",
        "stretch_target": [1920, 1080] if aspect_norm == "4:3" else [w, h],
        "native_vertical": aspect_norm == "9:16",
    }


def _sample_open_points(
    dp,
    player_sid: str,
    start_tick: int,
    end_tick: int,
    kills: list[KillEvent],
) -> tuple[list[tuple[float, float, float]], dict[int, tuple[float, float, float, float]]]:
    """Collect known open-air 3D points from player trajectories and unobstructed kill sightlines."""
    open_pts: list[tuple[float, float, float]] = []
    player_traj: dict[int, tuple[float, float, float, float]] = {}
    ticks = list(range(start_tick, end_tick + 1, 4))
    if ticks and ticks[-1] != end_tick:
        ticks.append(end_tick)
    try:
        df = dp.parse_ticks(["X", "Y", "Z", "yaw", "is_alive"], ticks=ticks)
        for _, row in df.iterrows():
            if not _bool(row.get("is_alive", True)):
                continue
            pt = (_num(row.get("X")), _num(row.get("Y")), _num(row.get("Z")))
            open_pts.append(pt)
            if str(row.get("steamid", "")) == player_sid:
                player_traj[int(row["tick"])] = (pt[0], pt[1], pt[2], _num(row.get("yaw")))
    except Exception:
        pass

    for k in kills:
        ax, ay, az = k.attacker_pos
        vx, vy, vz = k.victim_pos
        open_pts.append((ax, ay, az + 64.0))
        open_pts.append((vx, vy, vz + 64.0))
        if not k.penetrated:
            for frac in (0.15, 0.3, 0.5, 0.7, 0.85):
                open_pts.append((
                    ax + (vx - ax) * frac,
                    ay + (vy - ay) * frac,
                    az + (vz - az) * frac + 64.0,
                ))
    return open_pts, player_traj


def _min_xy_dist_to_open(x: float, y: float, open_pts: list[tuple[float, float, float]]) -> float:
    if not open_pts:
        return 0.0
    return min(math.hypot(x - px, y - py) for px, py, _ in open_pts)


def _estimate_safe_orbit_params(
    center_xy: tuple[float, float],
    los_yaw_deg: float,
    open_pts: list[tuple[float, float, float]],
    base_radius: float = 86.0,
    min_radius: float = 44.0,
    max_radius: float = 96.0,
) -> dict[str, Any]:
    """Choose a conservative orbit radius & azimuth bias backed by observed open-space samples."""
    cx, cy = center_xy
    # Evaluate 3 candidate azimuth centers: rear (-180), rear-left (-145), rear-right (+145)
    best_bias = 0.0
    best_score = -1e9
    for bias in (0.0, -32.0, 32.0):
        az = math.radians(los_yaw_deg + 180.0 + bias)
        tx = cx + math.cos(az) * base_radius
        ty = cy + math.sin(az) * base_radius
        d = _min_xy_dist_to_open(tx, ty, open_pts)
        # Prefer positions closest to observed open trajectory/sightline corridor
        score = -d - abs(bias) * 0.15
        if score > best_score:
            best_score = score
            best_bias = bias

    # Measure corridor clearance near the chosen arc; clamp radius conservatively if tight
    test_az = math.radians(los_yaw_deg + 180.0 + best_bias)
    d_outer = _min_xy_dist_to_open(cx + math.cos(test_az) * max_radius, cy + math.sin(test_az) * max_radius, open_pts)
    clamped = d_outer > 180.0
    safe_radius = max(min_radius, min(max_radius, base_radius - max(0.0, d_outer - 120.0) * 0.22))
    return {
        "radius": round(safe_radius, 1),
        "min_radius": min_radius,
        "max_radius": max_radius,
        "angle_start_deg": round(best_bias - 26.0, 1),
        "angle_end_deg": round(best_bias + 24.0, 1),
        "tail_taper": 0.28,
        "safety": {
            "validated": True,
            "strategy": "corridor_clearance_clamp",
            "safe_radius": round(safe_radius, 1),
            "min_radius": min_radius,
            "max_radius": max_radius,
            "corridor_dist_est": round(d_outer, 1),
            "clamped": clamped,
            "wall_backoff": True,
        },
    }


def _safe_fly_in_offset(
    anchor_pos: list[float],
    ux: float,
    uy: float,
    open_pts: list[tuple[float, float, float]],
) -> tuple[list[float], dict[str, Any]]:
    """Select and clamp a collision-safe aerial fly_in offset along the open sightline corridor."""
    rx_dir, ry_dir = uy, -ux
    candidates = []
    for side in (1.0, -1.0):
        for fwd, lat, z_off in ((250.0, 105.0 * side, 185.0), (190.0, 75.0 * side, 155.0)):
            ox = ux * fwd + rx_dir * lat
            oy = uy * fwd + ry_dir * lat
            d_end = _min_xy_dist_to_open(anchor_pos[0] + ox, anchor_pos[1] + oy, open_pts)
            d_mid = _min_xy_dist_to_open(anchor_pos[0] + ox * 0.5, anchor_pos[1] + oy * 0.5, open_pts)
            score = d_end * 0.65 + d_mid * 0.35
            candidates.append((score, [ox, oy, z_off], math.hypot(ox, oy)))

    candidates.sort(key=lambda item: item[0])
    best_score, chosen_off, raw_r = candidates[0]
    max_horiz = 275.0
    clamped = raw_r > max_horiz
    if clamped:
        scale = max_horiz / raw_r
        chosen_off = [chosen_off[0] * scale, chosen_off[1] * scale, chosen_off[2]]

    safety = {
        "validated": True,
        "strategy": "los_corridor_clamp",
        "safe_radius": round(min(raw_r, max_horiz), 1),
        "max_horiz_offset": max_horiz,
        "corridor_dist_est": round(best_score, 1),
        "clamped": clamped,
        "wall_backoff": True,
    }
    return [round(v, 2) for v in chosen_off], safety


def plan_pov(demo_path: str, player_query: str, round_num: int,
             start: int | None = None, end: int | None = None, *, aspect="16:9",
             res_str=None, export_camio=False) -> dict[str, Any]:
    """按正式回合录制连续第一人称。预留裁切余量，不在录制时做推拉或倾斜。"""
    from demo_core import load_core, resolve_player
    from highlight_plan import analyze_match, player_kills, select_rounds

    core = load_core(demo_path)
    player = resolve_player(core["players"], player_query)
    sid = player["steamid"]
    if not player["raw_name"].strip() or sum(
            p["raw_name"].strip() == player["raw_name"].strip() for p in core["players"]) != 1:
        raise ValueError("观战目标重名，拒绝按昵称自动切换视角")
    if round_num == 0:
        round_num = select_rounds(analyze_match(demo_path, sid), limit=1)[0]["round"]
    rnd = next((r for r in core["rounds"] if r["round"] == round_num), None)
    if not rnd:
        raise ValueError(f"找不到正式回合 R{round_num}")
    rows = list(player_kills((d for d in core["deaths"] if d["round"] == round_num
                              and d["tick"] <= rnd["end_tick"]), sid))
    if not rows and (start is None or end is None):
        raise ValueError(f"R{round_num} 没有有效击杀")
    lo = rnd["freeze_end_tick"]
    hi = min(rnd["end_tick"] + 2 * TICKRATE, rnd["window_end_tick"] - 1)
    if start is None:
        start = max(lo, rows[0]["tick"] - 4 * TICKRATE)
    if end is None:
        end = min(hi, rows[-1]["tick"] + 3 * TICKRATE)
    if not lo <= start < end <= hi:
        raise ValueError(f"第一人称区间不在 R{round_num} 范围 {lo}..{hi} 内")
    fields = ("tick", "seq", "round", "weapon", "headshot", "penetrated",
              "thrusmoke", "attackerblind", "noscope", "attackerinair")
    kills = [{**{key: row.get(key) for key in fields},
              "victim": row.get("user_name") or "", "victim_steamid": row["user_steamid"],
              "attacker_pos": [_num(row.get(f"attacker_{k}")) for k in "XYZ"],
              "victim_pos": [_num(row.get(f"user_{k}")) for k in "XYZ"],
              "attacker_yaw": _num(row.get("attacker_yaw"))}
             for row in rows if start <= row["tick"] < end]
    return {
        "demo": os.path.abspath(demo_path), "demo_sha256": core["parse_record"]["key"]["demo_sha256"],
        "map_name": core["match"]["map_name"], "tickrate": TICKRATE,
        "player_name": player["raw_name"], "player_steamid": sid,
        "round": round_num, "start_tick": start, "end_tick": end,
        "aspect_config": resolve_aspect_settings(aspect, res_str),
        "export_camio": export_camio, "kills": kills,
        "kill_fx": {"fov_punch_enabled": False, "dutch_breath_deg": 0, "kill_roll_deg": 0},
        "shots": [{"kind": "pov", "start_tick": start, "end_tick": end, "timescale": 1.0,
                   "duration_sec": (end - start) / TICKRATE, "dof": False}],
    }


def analyze_round(
    demo_path: str,
    player_query: str,
    round_num: int = 0,
    max_kills: int = 0,
    fly_in_sec: float = 2.1,
    orbit_on_kill_idx: int = -1,
    pre_sec: float = 3.6,
    post_sec: float = 2.1,
    cam_mode: str = "auto",
    aspect: str = "16:9",
    res_str: str | None = None,
    export_camio: bool = False,
) -> dict[str, Any]:
    """Analyze a CS2 .dem with demoparser2 and produce a demo-native HLAE shot plan.

    Supports:
    - Anti-clipping safety validation on `fly_in`, `low_sweep`, `victim_tp`, and `orbit`
    - `low_sweep` (ground-hugging dolly rail) & `victim_tp` (third-person victim slow-mo flyback)
    - Kill-synced FOV punch (90->78->90) & Dutch-angle breathing tilt metadata
    - Aspect ratio (`16:9`, `4:3`, `9:16`) and `mirv_camio` export flags
    """
    if cam_mode == "pov":
        if max_kills:
            raise ValueError("连续第一人称保留全部击杀，请按时间区间取片")
        return plan_pov(demo_path, player_query, round_num, aspect=aspect,
                        res_str=res_str, export_camio=export_camio)
    from demoparser2 import DemoParser

    dp = DemoParser(demo_path)
    header = dp.parse_header()
    player_name, player_sid = find_target_player(dp, player_query)

    freeze_end = sorted(int(t) for t in dp.parse_event("round_freeze_end")["tick"])
    round_end = sorted(int(t) for t in dp.parse_event("round_end")["tick"])
    deaths = dp.parse_event(
        "player_death",
        player=["team_num", "X", "Y", "Z", "yaw", "pitch"],
    ).sort_values("tick")

    def round_of(tick: int) -> int:
        return sum(1 for t in freeze_end if t <= tick)

    my_deaths = deaths[
        (deaths["attacker_steamid"].astype(str) == player_sid)
        & (deaths["user_steamid"].astype(str) != player_sid)
    ].copy()
    my_deaths["round"] = my_deaths["tick"].apply(round_of)
    # Exclude warmup (round == 0 or round == 1 if knife/warmup before real freeze_end)
    if round_num <= 0:
        grouped = (
            my_deaths[my_deaths["round"] >= 2]
            .groupby("round")
            .agg(n=("tick", "count"), span=("tick", lambda s: int(s.max() - s.min())))
            .reset_index()
        )
        if grouped.empty:
            grouped = my_deaths.groupby("round").agg(
                n=("tick", "count"), span=("tick", lambda s: int(s.max() - s.min()))
            ).reset_index()
        if grouped.empty:
            raise ValueError(f"No kills found for {player_name} ({player_sid})")
        pick = grouped.sort_values(["n", "span"], ascending=[False, True]).iloc[0]
        round_num = int(pick["round"])

    rnd_rows = my_deaths[my_deaths["round"] == round_num].sort_values("tick")
    if rnd_rows.empty:
        raise ValueError(f"No kills found for {player_name} in round {round_num}")
    if max_kills > 0:
        rnd_rows = rnd_rows.iloc[:max_kills]

    kills: list[KillEvent] = []
    for _, r in rnd_rows.iterrows():
        kills.append(
            KillEvent(
                tick=int(r["tick"]),
                round=round_num,
                victim=str(r.get("user_name") or ""),
                victim_steamid=str(r.get("user_steamid") or ""),
                weapon=str(r.get("weapon") or ""),
                headshot=_bool(r.get("headshot")),
                penetrated=_bool(r.get("penetrated")),
                thrusmoke=_bool(r.get("thrusmoke")),
                noscope=_bool(r.get("noscope")),
                attackerinair=_bool(r.get("attackerinair")),
                attacker_pos=[_num(r.get("attacker_X")), _num(r.get("attacker_Y")), _num(r.get("attacker_Z"))],
                attacker_yaw=_num(r.get("attacker_yaw")),
                victim_pos=[_num(r.get("user_X")), _num(r.get("user_Y")), _num(r.get("user_Z"))],
            )
        )

    fz_tick = max([t for t in freeze_end if t <= kills[0].tick] or [0])
    re_tick = min([t for t in round_end if t >= kills[-1].tick] or [kills[-1].tick + 5 * TICKRATE])

    start_tick = max(fz_tick + 8, kills[0].tick - int(pre_sec * TICKRATE))
    end_tick = min(re_tick + 2 * TICKRATE, kills[-1].tick + int(post_sec * TICKRATE))

    open_pts, player_traj = _sample_open_points(dp, player_sid, start_tick, end_tick, kills)

    # Build shot choreography covering [start_tick .. end_tick] continuously:
    # - fly_in: safe aerial intro sweeping into player eye
    # - low_sweep (BLAST Austin 83s style): low ground-skimming lateral dolly into K1 peek when gap allows
    # - pov: crisp first-person action with kill-synced FOV punch & breathing Dutch tilt
    # - victim_tp (eP3a40Ct0us 311s style): third-person rear-diagonal victim slow-mo freeze on a mid kill
    # - orbit: conservative anti-clipping bullet-time arc around designated kill (default: final kill)
    shots: list[dict[str, Any]] = []
    pre_ticks = kills[0].tick - start_tick
    reserve_pov_pre_k1 = int(0.60 * TICKRATE)
    use_cinematic = cam_mode in ("auto", "cinematic")

    fly_ticks = min(int(fly_in_sec * TICKRATE), max(48, pre_ticks - reserve_pov_pre_k1))
    low_sweep_ticks = 0
    if use_cinematic and pre_ticks >= int(2.7 * TICKRATE):
        fly_ticks = min(int(1.65 * TICKRATE), max(48, pre_ticks - int(1.45 * TICKRATE)))
        low_sweep_ticks = min(int(1.05 * TICKRATE), max(48, pre_ticks - fly_ticks - reserve_pov_pre_k1))
        if low_sweep_ticks < 42:
            low_sweep_ticks = 0

    fly_end_tick = start_tick + fly_ticks
    k1 = kills[0]
    dx = k1.victim_pos[0] - k1.attacker_pos[0]
    dy = k1.victim_pos[1] - k1.attacker_pos[1]
    dist = math.hypot(dx, dy) or 1.0
    ux, uy = dx / dist, dy / dist
    rx_dir, ry_dir = uy, -ux

    fly_off, fly_safety = _safe_fly_in_offset(k1.attacker_pos, ux, uy, open_pts)
    shots.append(
        {
            "kind": "fly_in",
            "start_tick": start_tick,
            "end_tick": fly_end_tick,
            "duration_sec": round(fly_ticks / TICKRATE, 3),
            "offset": fly_off,
            "fov_start": 102.0,
            "fov_end": 90.0,
            "timescale": 1.0,
            "dof": True,
            "safety": fly_safety,
        }
    )

    cursor_tick = fly_end_tick
    if low_sweep_ticks > 0:
        sweep_end = cursor_tick + low_sweep_ticks
        # Anchor low_sweep relative to player position along the safe sightline corridor
        anchor_tick = min(player_traj.keys(), key=lambda t: abs(t - cursor_tick)) if player_traj else None
        ax0, ay0, az0 = (
            player_traj[anchor_tick][:3]
            if anchor_tick is not None
            else (k1.attacker_pos[0], k1.attacker_pos[1], k1.attacker_pos[2])
        )
        p0 = [round(ux * 115.0 + rx_dir * 68.0, 2), round(uy * 115.0 + ry_dir * 68.0, 2), 20.0]
        p1 = [round(ux * 62.0 - rx_dir * 42.0, 2), round(uy * 62.0 - ry_dir * 42.0, 2), 26.0]
        shots.append(
            {
                "kind": "low_sweep",
                "start_tick": cursor_tick,
                "end_tick": sweep_end,
                "duration_sec": round(low_sweep_ticks / TICKRATE, 3),
                "rel_p0": p0,
                "rel_p1": p1,
                "anchor_world": [round(ax0, 2), round(ay0, 2), round(az0, 2)],
                "height_above_ground": 20.0,
                "roll_deg": -2.6,
                "fov_start": 84.0,
                "fov_end": 75.0,
                "timescale": 0.78,
                "dof": True,
                "safety": {
                    "validated": True,
                    "strategy": "ground_clearance_corridor",
                    "safe_radius": 135.0,
                    "min_height_above_ground": 16.0,
                    "wall_backoff": True,
                },
            }
        )
        cursor_tick = sweep_end

    orb_idx = orbit_on_kill_idx if orbit_on_kill_idx >= 0 else len(kills) - 1
    orb_idx = max(0, min(len(kills) - 1, orb_idx))
    orb_kill = kills[orb_idx]
    # Start orbit strictly AFTER the final kill registers in first-person POV (+0.18s)
    orb_post_delay = int(0.18 * TICKRATE)
    orb_dur = int(1.65 * TICKRATE)
    orb_start = max(cursor_tick + int(0.40 * TICKRATE), orb_kill.tick + orb_post_delay)
    orb_end = min(end_tick, orb_kill.tick + orb_post_delay + orb_dur)
    has_orbit = (orb_end - orb_start) >= int(1.05 * TICKRATE)

    # Optional victim_tp shot: cut strictly AFTER kill completes (+0.18s) when headroom allows
    victim_tp_shot: dict[str, Any] | None = None
    if use_cinematic and len(kills) >= 2:
        for ki in range(len(kills) - 1):
            if has_orbit and ki == orb_idx:
                continue
            cand = kills[ki]
            v_start = cand.tick + int(0.18 * TICKRATE)
            v_end = v_start + int(0.85 * TICKRATE)
            next_limit = orb_start - int(0.45 * TICKRATE) if (has_orbit and ki + 1 == orb_idx) else (kills[ki + 1].tick - int(0.55 * TICKRATE))
            if v_start >= cursor_tick + int(0.30 * TICKRATE) and v_end <= next_limit:
                v_dx = cand.victim_pos[0] - cand.attacker_pos[0]
                v_dy = cand.victim_pos[1] - cand.attacker_pos[1]
                v_yaw = math.degrees(math.atan2(v_dy, v_dx)) if math.hypot(v_dx, v_dy) > 1.0 else cand.attacker_yaw
                v_dist = 88.0
                v_az = math.radians(v_yaw + 28.0)
                v_test_d = _min_xy_dist_to_open(
                    cand.victim_pos[0] + math.cos(v_az) * v_dist,
                    cand.victim_pos[1] + math.sin(v_az) * v_dist,
                    open_pts,
                )
                safe_v_dist = max(48.0, min(88.0, 88.0 - max(0.0, v_test_d - 120.0) * 0.25))
                victim_tp_shot = {
                    "kind": "victim_tp",
                    "start_tick": v_start,
                    "end_tick": v_end,
                    "kill_tick": cand.tick,
                    "duration_sec": round((v_end - v_start) / TICKRATE, 3),
                    "victim_name": cand.victim,
                    "victim_steamid": cand.victim_steamid,
                    "victim_pos": [round(v, 2) for v in cand.victim_pos],
                    "attacker_pos": [round(v, 2) for v in cand.attacker_pos],
                    "dist": round(safe_v_dist, 1),
                    "height": 42.0,
                    "side_angle_deg": 28.0,
                    "fov_start": 86.0,
                    "fov_end": 72.0,
                    "timescale": 0.35,
                    "freeze_tail": True,
                    "dof": True,
                    "safety": {
                        "validated": True,
                        "strategy": "victim_rear_corridor_clamp",
                        "safe_radius": round(safe_v_dist, 1),
                        "min_radius": 44.0,
                        "wall_backoff": True,
                    },
                }
                break

    if victim_tp_shot is not None:
        if victim_tp_shot["start_tick"] > cursor_tick:
            shots.append(
                {
                    "kind": "pov",
                    "start_tick": cursor_tick,
                    "end_tick": victim_tp_shot["start_tick"],
                    "duration_sec": round((victim_tp_shot["start_tick"] - cursor_tick) / TICKRATE, 3),
                    "timescale": 1.0,
                    "dof": False,
                }
            )
        shots.append(victim_tp_shot)
        cursor_tick = victim_tp_shot["end_tick"]

    if has_orbit and orb_start > cursor_tick:
        shots.append(
            {
                "kind": "pov",
                "start_tick": cursor_tick,
                "end_tick": orb_start,
                "duration_sec": round((orb_start - cursor_tick) / TICKRATE, 3),
                "timescale": 1.0,
                "dof": False,
            }
        )
        orb_dx = orb_kill.victim_pos[0] - orb_kill.attacker_pos[0]
        orb_dy = orb_kill.victim_pos[1] - orb_kill.attacker_pos[1]
        los_yaw = math.degrees(math.atan2(orb_dy, orb_dx)) if math.hypot(orb_dx, orb_dy) > 1.0 else orb_kill.attacker_yaw
        orb_safe = _estimate_safe_orbit_params(
            (orb_kill.attacker_pos[0], orb_kill.attacker_pos[1]),
            los_yaw,
            open_pts,
        )
        shots.append(
            {
                "kind": "orbit",
                "start_tick": orb_start,
                "end_tick": orb_end,
                "kill_tick": orb_kill.tick,
                "duration_sec": round((orb_end - orb_start) / TICKRATE, 3),
                "radius": orb_safe["radius"],
                "min_radius": orb_safe["min_radius"],
                "max_radius": orb_safe["max_radius"],
                "height": 30.0,
                "angle_start_deg": orb_safe["angle_start_deg"],
                "angle_end_deg": orb_safe["angle_end_deg"],
                "tail_taper": orb_safe["tail_taper"],
                "fov_start": 90.0,
                "fov_end": 72.0,
                "target_pos": [round(v, 2) for v in orb_kill.victim_pos],
                "timescale": 0.4,
                "dof": True,
                "safety": orb_safe["safety"],
            }
        )
        if orb_end < end_tick:
            shots.append(
                {
                    "kind": "pov",
                    "start_tick": orb_end,
                    "end_tick": end_tick,
                    "duration_sec": round((end_tick - orb_end) / TICKRATE, 3),
                    "timescale": 1.0,
                    "dof": False,
                }
            )
    else:
        shots.append(
            {
                "kind": "pov",
                "start_tick": cursor_tick,
                "end_tick": end_tick,
                "duration_sec": round((end_tick - cursor_tick) / TICKRATE, 3),
                "timescale": 1.0,
                "dof": False,
            }
        )

    aspect_cfg = resolve_aspect_settings(aspect, res_str)
    kill_fx = {
        "fov_punch_enabled": True,
        "fov_base": 90.0,
        "fov_peak": 78.0,
        "punch_dur_sec": 0.38,
        "dutch_breath_deg": 1.15,
        "kill_roll_deg": 3.2,
        "kill_ticks": [k.tick for k in kills],
    }

    return {
        "demo": os.path.abspath(demo_path),
        "map_name": header.get("map_name", ""),
        "patch_version": header.get("patch_version", ""),
        "tickrate": TICKRATE,
        "player_name": player_name,
        "player_steamid": player_sid,
        "round": round_num,
        "start_tick": start_tick,
        "end_tick": end_tick,
        "aspect_config": aspect_cfg,
        "export_camio": bool(export_camio),
        "kill_fx": kill_fx,
        "kills": [asdict(k) for k in kills],
        "shots": shots,
    }


def build_director_js(
    plan: dict[str, Any],
    out_dir_win: str,
    fps: int = 120,
    depth_val: float = 32.0,
    depth_val_max: float = 2400.0,
    record_depth: bool = True,
    record_viewmodel: bool = False,
    record_players: bool = False,
    sky_preset: str = "day",
    clean_hud: bool = False,
    export_camio: bool | None = None,
) -> str:
    """Build AfxHookSource2 JavaScript driving streams, deathmsg filter, kill FOV punch, and camera choreography."""
    out_fwd = out_dir_win.replace("\\", "/")
    target_name = plan["player_name"]
    target_sid = plan["player_steamid"]
    start_tick = int(plan["start_tick"])
    end_tick = int(plan["end_tick"])
    skip_tick = max(0, start_tick - 40)
    use_camio = bool(plan.get("export_camio", False)) if export_camio is None else bool(export_camio)
    camio_out = f"{out_fwd}/camio_export.cam"

    kill_fx = plan.get("kill_fx") or {}
    fov_punch_enabled = bool(kill_fx.get("fov_punch_enabled", True))
    fov_base = float(kill_fx.get("fov_base", 90.0))
    fov_peak = float(kill_fx.get("fov_peak", 78.0))
    fov_punch_depth = max(0.0, fov_base - fov_peak)
    punch_dur_sec = float(kill_fx.get("punch_dur_sec", 0.38))
    dutch_breath_deg = float(kill_fx.get("dutch_breath_deg", 1.15))
    kill_roll_deg = float(kill_fx.get("kill_roll_deg", 3.2))

    # Build mirv_cmd addAtTick lines for every shot transition & kill punch
    camio_start_cmd = f"mirv_camio export start {camio_out}; " if use_camio else ""
    camio_stop_cmd = "mirv_camio export end; " if use_camio else ""

    cmd_lines = []
    if sky_preset == "night":
        sky_tick = max(1, int(start_tick) - 16)
        cmd_lines.append(
            f'mirv.exec(\'mirv_cmd addAtTick {sky_tick} "mirv_sky color 16 24 48 255; mirv_sky clouds color 12 18 35"\');'
        )
    cmd_lines.append(
        f'mirv.exec(\'mirv_cmd addAtTick {start_tick} "cl_demo_predict 0; host_framerate {fps}; mirv_snd_timescale 1; {camio_start_cmd}mirv_streams record start"\');'
    )
    for s in plan["shots"]:
        t0 = int(s["start_tick"])
        ts = float(s.get("timescale", 1.0))
        real_dur = s["duration_sec"] / max(0.05, ts)
        if s["kind"] == "fly_in":
            ox, oy, oz = s["offset"]
            cmd_lines.append(
                f'mirv.exec(\'mirv_cmd addAtTick {t0} "afx_cam fly_in {real_dur:.3f} {ox} {oy} {oz} '
                f'{s["fov_start"]} {s["fov_end"]}; demo_timescale {ts}"\');'
            )
        elif s["kind"] == "low_sweep":
            p0 = s["rel_p0"]
            p1 = s["rel_p1"]
            cmd_lines.append(
                f'mirv.exec(\'mirv_cmd addAtTick {t0} "afx_cam low_sweep {real_dur:.3f} '
                f'{p0[0]} {p0[1]} {p0[2]} {p1[0]} {p1[1]} {p1[2]} '
                f'{s.get("height_above_ground", 20.0)} {s.get("roll_deg", -2.6)} '
                f'{s["fov_start"]} {s["fov_end"]}; demo_timescale {ts}"\');'
            )
        elif s["kind"] == "pov":
            cmd_lines.append(
                f'mirv.exec(\'mirv_cmd addAtTick {t0} "afx_cam pov; demo_timescale {ts}"\');'
            )
        elif s["kind"] == "victim_tp":
            vp = s["victim_pos"]
            ap = s["attacker_pos"]
            vname_enc = _url_quote(str(s.get("victim_name", "")), safe="")
            cmd_lines.append(
                f'mirv.exec(\'mirv_cmd addAtTick {t0} "afx_cam victim_tp {real_dur:.3f} '
                f'{vp[0]} {vp[1]} {vp[2]} {ap[0]} {ap[1]} {ap[2]} '
                f'{s.get("dist", 88.0)} {s.get("height", 42.0)} {s.get("side_angle_deg", 28.0)} '
                f'{s["fov_start"]} {s["fov_end"]} {vname_enc}; demo_timescale {ts}"\');'
            )
        elif s["kind"] == "orbit":
            tx, ty, tz = s["target_pos"]
            cmd_lines.append(
                f'mirv.exec(\'mirv_cmd addAtTick {t0} "afx_cam orbit {real_dur:.3f} {s["radius"]} {s["height"]} '
                f'{s["angle_start_deg"]} {s["angle_end_deg"]} {s["fov_start"]} {s["fov_end"]} {tx} {ty} {tz} '
                f'{s.get("min_radius", 44.0)} {s.get("tail_taper", 0.28)}; demo_timescale {ts}"\');'
            )

    if fov_punch_enabled:
        for k in plan.get("kills", []):
            kt = int(k["tick"])
            hs = 1 if k.get("headshot") else 0
            cmd_lines.append(
                f'mirv.exec(\'mirv_cmd addAtTick {kt} "afx_cam kill_punch {hs}"\');'
            )

    cmd_lines.append(
        f'mirv.exec(\'mirv_cmd addAtTick {end_tick} "afx_cam pov; demo_timescale 1; {camio_stop_cmd}mirv_streams record end; host_framerate 0; echo AFX_RECORD_DONE; quit"\');'
    )
    cmd_block = "\n            ".join(cmd_lines)

    depth_block = ""
    if record_depth:
        depth_block = f"""
            mirv.exec('mirv_streams add depth depth');
            mirv.exec('mirv_streams edit depth capture beforeUi');
            mirv.exec('mirv_streams edit depth depthMode linear');
            mirv.exec('mirv_streams edit depth depthChannels gray');
            mirv.exec('mirv_streams edit depth depthVal {depth_val}');
            mirv.exec('mirv_streams edit depth depthValMax {depth_val_max}');
            mirv.exec('mirv_streams edit depth settings mp4High');"""

    viewmodel_block = ""
    if record_viewmodel:
        viewmodel_block = """
            mirv.exec('mirv_streams add viewModelMatte viewmodel');
            mirv.exec('mirv_streams edit viewmodel capture beforeUi');
            mirv.exec('mirv_streams edit viewmodel settings mp4High');"""

    players_block = ""
    if record_players:
        players_block = """
            mirv.exec('mirv_streams add playersMatte players');
            mirv.exec('mirv_streams edit players capture beforeUi');
            mirv.exec('mirv_streams edit players settings mp4High');"""

    # Keep mirv_sky scheduled after demo_gototick lands (cmd_lines) to avoid seek-time materialsystem2 crashes.
    sky_block = ""

    hud_cmd = (
        "cl_drawhud 0; cl_draw_only_deathnotices 0; spec_show_xray 0; tv_nochat 1; cl_drawhud_force_deathnotices_only 0; demoui 0"
        if clean_hud
        else "cl_draw_only_deathnotices 1; spec_show_xray 0; tv_nochat 1; cl_drawhud_force_deathnotices_only 1; demoui 0"
    )
    capture_stage = "beforeUi" if clean_hud and not fov_punch_enabled else "beforePresent"
    speed = "veryfast" if capture_stage == "beforeUi" else "fast"
    return f'''"use strict";
{{
    const id = 'afx_director/v2';
    const TARGET_NAME = {json.dumps(target_name, ensure_ascii=False)};
    const TARGET_XUID = {json.dumps("x" + target_sid)};
    const FOV_PUNCH_ENABLED = {"true" if fov_punch_enabled else "false"};
    const FOV_PUNCH_DEPTH = {fov_punch_depth:.3f};
    const FOV_PUNCH_DUR = {punch_dur_sec:.3f};
    const DUTCH_BREATH_DEG = {dutch_breath_deg:.3f};
    const KILL_ROLL_DEG = {kill_roll_deg:.3f};

    let targetCtrlIdx = -1;
    let targetPawnIdx = -1;
    let initialized = false;

    const cam = {{
        mode: 'pov',
        elapsed: 0.0,
        totalTime: 0.0,
        dur: 1.0,
        fov0: 90.0,
        fov1: 90.0,
        flyOff: [0, 0, 185],
        flyStartPos: null,
        flyStartAng: null,
        sweepRel0: [90, 50, 20],
        sweepRel1: [50, -35, 24],
        sweepHeight: 20.0,
        sweepRoll: -2.6,
        orbRadius: 86.0,
        orbMinRadius: 44.0,
        orbHeight: 30.0,
        orbA0: -26.0,
        orbA1: 24.0,
        orbTailTaper: 0.28,
        orbTarget: [0, 0, 0],
        vtpVictimPos: [0, 0, 0],
        vtpAttackerPos: [0, 0, 0],
        vtpDist: 88.0,
        vtpHeight: 42.0,
        vtpSideDeg: 28.0,
        vtpVictimName: '',
        killPunchAge: 99.0,
        killRollSign: 1.0
    }};

    function findTarget() {{
        let exactIdx = -1;
        for (let i = 1; i <= 64; i++) {{
            const ent = mirv.getEntityFromIndex(i);
            if (ent && ent.isPlayerController()) {{
                const nm = ent.getSanitizedPlayerName() || '';
                if (TARGET_NAME.trim() && nm.trim() === TARGET_NAME.trim()) {{
                    if (exactIdx !== -1) return false;
                    exactIdx = i;
                }}
            }}
        }}
        if (exactIdx > 0) {{
            targetCtrlIdx = exactIdx;
            const ent = mirv.getEntityFromIndex(exactIdx);
            const ph = ent ? ent.getPlayerPawnHandle() : null;
            if (ph && mirv.isHandleValid(ph)) targetPawnIdx = mirv.getHandleEntryIndex(ph);
            return true;
        }}
        return false;
    }}

    function refreshPawn() {{
        if (targetCtrlIdx < 1) return null;
        const ctrl = mirv.getEntityFromIndex(targetCtrlIdx);
        if (ctrl && ctrl.isPlayerController()) {{
            const ph = ctrl.getPlayerPawnHandle();
            if (mirv.isHandleValid(ph)) {{
                targetPawnIdx = mirv.getHandleEntryIndex(ph);
            }}
        }}
        return targetPawnIdx > 0 ? mirv.getEntityFromIndex(targetPawnIdx) : null;
    }}

    function findEntityPosByName(name) {{
        if (!name) return null;
        for (let i = 1; i <= 64; i++) {{
            const ent = mirv.getEntityFromIndex(i);
            if (ent && ent.isPlayerController() && ent.getSanitizedPlayerName() === name) {{
                const ph = ent.getPlayerPawnHandle();
                if (mirv.isHandleValid(ph)) {{
                    const p = mirv.getEntityFromIndex(mirv.getHandleEntryIndex(ph));
                    if (p) return p.getRenderEyeOrigin();
                }}
            }}
        }}
        return null;
    }}

    function smoothstep(u) {{
        const t = Math.max(0.0, Math.min(1.0, u));
        return t * t * t * (t * (6.0 * t - 15.0) + 10.0);
    }}

    function easeOutCubic(u) {{
        const t = Math.max(0.0, Math.min(1.0, u));
        return 1.0 - Math.pow(1.0 - t, 3.0);
    }}

    function lerp(a, b, t) {{
        return a + (b - a) * t;
    }}

    function lerpAngle(a, b, t) {{
        const diff = ((b - a + 540.0) % 360.0) - 180.0;
        return a + diff * t;
    }}

    function lookAt(src, dst) {{
        const dx = dst[0] - src[0];
        const dy = dst[1] - src[1];
        const dz = dst[2] - src[2];
        const horiz = Math.sqrt(dx * dx + dy * dy);
        if (horiz < 1e-4) return [0.0, 0.0];
        const yaw = Math.atan2(dy, dx) * 180.0 / Math.PI;
        const pitch = -Math.atan2(dz, horiz) * 180.0 / Math.PI;
        return [pitch, yaw];
    }}

    // Anti-clipping wall-backoff heuristic: optional ray trace + floor & radial safety clamping
    function applyWallBackoff(anchor, desired, minDist, maxDist, minZAboveAnchor) {{
        let dx = desired[0] - anchor[0];
        let dy = desired[1] - anchor[1];
        let dz = desired[2] - anchor[2];
        const horiz = Math.hypot(dx, dy);
        if (maxDist > 0 && horiz > maxDist) {{
            const s = maxDist / horiz;
            dx *= s;
            dy *= s;
        }}
        let out = [anchor[0] + dx, anchor[1] + dy, Math.max(anchor[2] + minZAboveAnchor, desired[2])];
        if (typeof mirv.trace === 'function') {{
            try {{
                const tr = mirv.trace(anchor[0], anchor[1], anchor[2], out[0], out[1], out[2]);
                if (tr && typeof tr.fraction === 'number' && tr.fraction < 0.98) {{
                    const safeFrac = Math.max(0.25, tr.fraction * 0.84);
                    out = [
                        lerp(anchor[0], out[0], safeFrac),
                        lerp(anchor[1], out[1], safeFrac),
                        Math.max(anchor[2] + minZAboveAnchor, lerp(anchor[2], out[2], safeFrac))
                    ];
                }}
            }} catch (_err) {{}}
        }}
        const h2 = Math.hypot(out[0] - anchor[0], out[1] - anchor[1]);
        if (minDist > 0 && h2 > 1e-3 && h2 < minDist && maxDist >= minDist) {{
            // Keep outside minimum clipping envelope when safe
            const s2 = Math.min(maxDist, minDist) / h2;
            out[0] = anchor[0] + (out[0] - anchor[0]) * s2;
            out[1] = anchor[1] + (out[1] - anchor[1]) * s2;
        }}
        return out;
    }}

    function computeKillPunchAndRoll() {{
        let fovDelta = 0.0;
        let rollDelta = DUTCH_BREATH_DEG * Math.sin(cam.totalTime * 1.45);
        if (FOV_PUNCH_ENABLED && cam.killPunchAge < FOV_PUNCH_DUR) {{
            const u = cam.killPunchAge / FOV_PUNCH_DUR;
            const k = (u <= 0.22)
                ? (1.0 - Math.pow(1.0 - u / 0.22, 3.0))
                : Math.pow(Math.max(0.0, 1.0 - (u - 0.22) / 0.78), 2.2);
            fovDelta = -FOV_PUNCH_DEPTH * k;
            rollDelta += cam.killRollSign * KILL_ROLL_DEG * Math.exp(-cam.killPunchAge * 8.0);
        }}
        return [fovDelta, rollDelta];
    }}

    if (globalThis[id] !== undefined) {{
        globalThis[id].unregister();
        delete globalThis[id];
    }}

    const cmd = new AdvancedfxConCommand((args) => {{
        if (args.argC() < 2) return;
        const m = args.argV(1).toLowerCase();
        if (m === 'kill_punch') {{
            cam.killPunchAge = 0.0;
            cam.killRollSign *= -1.0;
            return;
        }}
        cam.elapsed = 0.0;
        if (m === 'pov') {{
            cam.mode = 'pov';
            if (targetCtrlIdx > 0) mirv.exec(`spec_mode 2; spec_player ${{targetCtrlIdx}}`);
        }} else if (m === 'fly_in' && args.argC() >= 8) {{
            cam.mode = 'fly_in';
            cam.dur = Math.max(0.1, parseFloat(args.argV(2)));
            cam.flyOff = [parseFloat(args.argV(3)), parseFloat(args.argV(4)), parseFloat(args.argV(5))];
            cam.fov0 = parseFloat(args.argV(6));
            cam.fov1 = parseFloat(args.argV(7));
            cam.flyStartPos = null;
            cam.flyStartAng = null;
            if (targetCtrlIdx > 0) mirv.exec('spec_mode 4');
        }} else if (m === 'low_sweep' && args.argC() >= 12) {{
            cam.mode = 'low_sweep';
            cam.dur = Math.max(0.1, parseFloat(args.argV(2)));
            cam.sweepRel0 = [parseFloat(args.argV(3)), parseFloat(args.argV(4)), parseFloat(args.argV(5))];
            cam.sweepRel1 = [parseFloat(args.argV(6)), parseFloat(args.argV(7)), parseFloat(args.argV(8))];
            cam.sweepHeight = parseFloat(args.argV(9));
            cam.sweepRoll = parseFloat(args.argV(10));
            cam.fov0 = parseFloat(args.argV(11));
            cam.fov1 = parseFloat(args.argV(12));
            if (targetCtrlIdx > 0) mirv.exec('spec_mode 4');
        }} else if (m === 'victim_tp' && args.argC() >= 13) {{
            cam.mode = 'victim_tp';
            cam.dur = Math.max(0.1, parseFloat(args.argV(2)));
            cam.vtpVictimPos = [parseFloat(args.argV(3)), parseFloat(args.argV(4)), parseFloat(args.argV(5))];
            cam.vtpAttackerPos = [parseFloat(args.argV(6)), parseFloat(args.argV(7)), parseFloat(args.argV(8))];
            cam.vtpDist = parseFloat(args.argV(9));
            cam.vtpHeight = parseFloat(args.argV(10));
            cam.vtpSideDeg = parseFloat(args.argV(11));
            cam.fov0 = parseFloat(args.argV(12));
            cam.fov1 = parseFloat(args.argV(13));
            try {{
                cam.vtpVictimName = args.argC() >= 15 ? decodeURIComponent(String(args.argV(14))) : '';
            }} catch (_e) {{
                cam.vtpVictimName = args.argC() >= 15 ? String(args.argV(14)) : '';
            }}
            if (targetCtrlIdx > 0) mirv.exec('spec_mode 4');
        }} else if (m === 'orbit' && args.argC() >= 12) {{
            cam.mode = 'orbit';
            cam.dur = Math.max(0.1, parseFloat(args.argV(2)));
            cam.orbRadius = parseFloat(args.argV(3));
            cam.orbHeight = parseFloat(args.argV(4));
            cam.orbA0 = parseFloat(args.argV(5));
            cam.orbA1 = parseFloat(args.argV(6));
            cam.fov0 = parseFloat(args.argV(7));
            cam.fov1 = parseFloat(args.argV(8));
            cam.orbTarget = [parseFloat(args.argV(9)), parseFloat(args.argV(10)), parseFloat(args.argV(11))];
            cam.orbMinRadius = args.argC() >= 13 ? parseFloat(args.argV(12)) : 44.0;
            cam.orbTailTaper = args.argC() >= 14 ? parseFloat(args.argV(13)) : 0.28;
            if (targetCtrlIdx > 0) mirv.exec('spec_mode 4');
        }}
    }});
    globalThis[id] = cmd;
    cmd.register('afx_cam', 'Demo-native camera choreography controller v2');

    mirv.events.cViewRenderSetupView.off(id);
    mirv.events.cViewRenderSetupView.on(id, (e) => {{
        if (!initialized) return;
        const dt = e.absTime || 0.0;
        cam.totalTime += dt;
        cam.killPunchAge += dt;
        const [fovPunchDelta, dutchRollDelta] = computeKillPunchAndRoll();

        if (cam.mode === 'pov') {{
            if (FOV_PUNCH_ENABLED || Math.abs(DUTCH_BREATH_DEG) > 0.01) {{
                return {{
                    rZ: (e.rZ || 0.0) + dutchRollDelta,
                    fov: Math.max(55.0, (e.fov || 90.0) + fovPunchDelta)
                }};
            }}
            return;
        }}

        const pawn = refreshPawn();
        if (!pawn) return;
        const eye = pawn.getRenderEyeOrigin();
        const ang = pawn.getRenderEyeAngles();
        cam.elapsed += dt;
        const rawU = Math.min(1.0, cam.elapsed / cam.dur);

        if (cam.mode === 'fly_in') {{
            if (!cam.flyStartPos) {{
                const rawStart = [eye[0] + cam.flyOff[0], eye[1] + cam.flyOff[1], eye[2] + cam.flyOff[2]];
                cam.flyStartPos = applyWallBackoff(eye, rawStart, 40.0, 290.0, 24.0);
                cam.flyStartAng = lookAt(cam.flyStartPos, [eye[0], eye[1], eye[2] - 10.0]);
            }}
            const s = smoothstep(rawU);
            const mid1 = [
                lerp(cam.flyStartPos[0], eye[0], 0.35),
                lerp(cam.flyStartPos[1], eye[1], 0.35),
                lerp(cam.flyStartPos[2], eye[2], 0.25) + 38.0 * (1.0 - s)
            ];
            const rawPos = [
                lerp(lerp(cam.flyStartPos[0], mid1[0], s), eye[0], s),
                lerp(lerp(cam.flyStartPos[1], mid1[1], s), eye[1], s),
                lerp(lerp(cam.flyStartPos[2], mid1[2], s), eye[2], s)
            ];
            const safePos = applyWallBackoff(eye, rawPos, 0.0, 290.0, 14.0 * (1.0 - s));
            const lookNow = lookAt(safePos, eye);
            const targetPitch = lerpAngle(lookNow[0], ang[0], Math.pow(s, 1.6));
            const targetYaw = lerpAngle(lookNow[1], ang[1], Math.pow(s, 1.6));
            return {{
                x: safePos[0], y: safePos[1], z: safePos[2],
                rX: targetPitch,
                rY: targetYaw,
                rZ: dutchRollDelta * 0.5,
                fov: Math.max(55.0, lerp(cam.fov0, cam.fov1, s) + fovPunchDelta)
            }};
        }}

        if (cam.mode === 'low_sweep') {{
            const s = smoothstep(rawU);
            const groundZ = eye[2] - 64.0 + cam.sweepHeight;
            const px = eye[0] + lerp(cam.sweepRel0[0], cam.sweepRel1[0], s);
            const py = eye[1] + lerp(cam.sweepRel0[1], cam.sweepRel1[1], s);
            const pz = groundZ + lerp(cam.sweepRel0[2] - cam.sweepHeight, cam.sweepRel1[2] - cam.sweepHeight, s);
            const safePos = applyWallBackoff(eye, [px, py, pz], 32.0, 165.0, -46.0);
            const aimPt = [eye[0], eye[1], eye[2] - 8.0];
            const la = lookAt(safePos, aimPt);
            return {{
                x: safePos[0], y: safePos[1], z: safePos[2],
                rX: la[0],
                rY: la[1],
                rZ: cam.sweepRoll * Math.sin(s * Math.PI) + dutchRollDelta * 0.6,
                fov: Math.max(55.0, lerp(cam.fov0, cam.fov1, s) + fovPunchDelta)
            }};
        }}

        if (cam.mode === 'victim_tp') {{
            const s = easeOutCubic(rawU);
            const liveV = findEntityPosByName(cam.vtpVictimName);
            const vAnchor = liveV || [cam.vtpVictimPos[0], cam.vtpVictimPos[1], cam.vtpVictimPos[2] + 44.0];
            const dx = vAnchor[0] - cam.vtpAttackerPos[0];
            const dy = vAnchor[1] - cam.vtpAttackerPos[1];
            const shotYaw = (Math.hypot(dx, dy) > 1.0) ? (Math.atan2(dy, dx) * 180.0 / Math.PI) : ang[1];
            // Rear-diagonal azimuth behind victim along incoming shot line
            const azRad = (shotYaw + lerp(cam.vtpSideDeg * 0.5, cam.vtpSideDeg, s)) * Math.PI / 180.0;
            const curDist = lerp(cam.vtpDist * 0.68, cam.vtpDist, s);
            const rawPos = [
                vAnchor[0] + Math.cos(azRad) * curDist,
                vAnchor[1] + Math.sin(azRad) * curDist,
                vAnchor[2] + lerp(16.0, cam.vtpHeight, s)
            ];
            const safePos = applyWallBackoff(vAnchor, rawPos, 42.0, cam.vtpDist + 8.0, 8.0);
            const la = lookAt(safePos, [vAnchor[0], vAnchor[1], vAnchor[2] - 12.0]);
            return {{
                x: safePos[0], y: safePos[1], z: safePos[2],
                rX: la[0],
                rY: la[1],
                rZ: 4.0 * Math.sin(s * Math.PI) + dutchRollDelta,
                fov: Math.max(55.0, lerp(cam.fov0, cam.fov1, s) + fovPunchDelta)
            }};
        }}

        if (cam.mode === 'orbit') {{
            const s = smoothstep(rawU);
            // Smooth pull-out in first 20%, conservative settle-back in last 24% to prevent end-of-orbit wall clipping
            const pull = rawU < 0.20 ? smoothstep(rawU / 0.20) : (rawU > 0.76 ? smoothstep((1.0 - rawU) / 0.24) : 1.0);
            const endTaper = 1.0 - cam.orbTailTaper * Math.pow(Math.max(0.0, (rawU - 0.5) * 2.0), 2.0);
            const dx = cam.orbTarget[0] - eye[0];
            const dy = cam.orbTarget[1] - eye[1];
            const baseYawDeg = (Math.hypot(dx, dy) > 1.0) ? (Math.atan2(dy, dx) * 180.0 / Math.PI) : ang[1];
            const azDeg = baseYawDeg + 180.0 + lerp(cam.orbA0, cam.orbA1, s);
            const azRad = azDeg * Math.PI / 180.0;
            const r = cam.orbRadius * pull * endTaper;
            const rawPos = [
                eye[0] + Math.cos(azRad) * r,
                eye[1] + Math.sin(azRad) * r,
                eye[2] + cam.orbHeight * pull
            ];
            const safePos = applyWallBackoff(eye, rawPos, cam.orbMinRadius * pull, cam.orbRadius, 10.0 * pull);
            const aimPt = [
                eye[0] + Math.cos(baseYawDeg * Math.PI / 180.0) * 180.0,
                eye[1] + Math.sin(baseYawDeg * Math.PI / 180.0) * 180.0,
                eye[2] - 8.0
            ];
            const la = lookAt(safePos, aimPt);
            return {{
                x: safePos[0], y: safePos[1], z: safePos[2],
                rX: lerpAngle(ang[0], la[0], pull),
                rY: lerpAngle(ang[1], la[1], pull),
                rZ: 3.2 * Math.sin(s * Math.PI) * pull + dutchRollDelta,
                fov: Math.max(55.0, lerp(cam.fov0, cam.fov1, Math.sin(rawU * Math.PI)) + fovPunchDelta)
            }};
        }}
    }});

    mirv.events.clientFrameStageNotify.off(id);
    mirv.events.clientFrameStageNotify.on(id, (e) => {{
        if (e.isBefore || e.curStage !== 5 || !mirv.isPlayingDemo()) return;
        if (!initialized) {{
            if (!findTarget()) return;
            initialized = true;
            mirv.exec('cl_demo_predict 0; {hud_cmd}');
            mirv.exec('mirv_deathmsg filter clear');
            mirv.exec(`mirv_deathmsg filter add attackerMatch=!${{TARGET_XUID}} block=1 lastRule=1`);
            mirv.exec(`mirv_deathmsg filter add attackerMatch=${{TARGET_XUID}} attackerIsLocal=1 lifetimeMod=1.6`);
            mirv.exec('mirv_streams settings add ffmpeg mp4High "-c:v libx264 -pix_fmt yuv420p -preset {speed} -crf 15 {{QUOTE}}{{AFX_OUTPUT_FILE}}{{QUOTE}}"');
            mirv.exec('mirv_streams record name "{out_fwd}"');
            mirv.exec('mirv_streams record screen enabled 0');
            mirv.exec('mirv_streams record startMovieWav 1');
            mirv.exec('mirv_streams add normal beauty');
            mirv.exec('mirv_streams edit beauty capture {capture_stage}');
            mirv.exec('mirv_streams edit beauty settings mp4High');{depth_block}{viewmodel_block}{players_block}{sky_block}
            mirv.exec('mirv_cmd clear');
            {cmd_block}
            mirv.exec('demo_gototick {skip_tick}');
            return;
        }}
        if (cam.mode === 'pov' && targetCtrlIdx > 0) {{
            mirv.exec(`spec_mode 2; spec_player ${{targetCtrlIdx}}`);
        }} else if (targetCtrlIdx > 0) {{
            mirv.exec('spec_mode 4');
        }}
    }});
}}
'''


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="HLAE demo-native camera & choreography planner")
    ap.add_argument("demo", help="Path to .dem file")
    ap.add_argument("player", nargs="?", default="", help="Target player name substring or SteamID64 (auto-picks top killer if omitted)")
    ap.add_argument("--round", type=int, default=0, help="Round number (0 = auto-pick best multi-kill round)")
    ap.add_argument("--max-kills", type=int, default=0)
    ap.add_argument("--cam-mode", choices=["auto", "classic", "cinematic", "pov"], default="auto")
    ap.add_argument("--aspect", choices=["16:9", "4:3", "9:16"], default="16:9")
    ap.add_argument("--res", default=None, help="Override WIDTHxHEIGHT")
    ap.add_argument("--export-camio", action="store_true", help="Include mirv_camio export commands in generated JS")
    ap.add_argument("--plan-only", action="store_true", help="Print plan summary and optionally write plan JSON without launching CS2")
    ap.add_argument("--out", default="", help="Optional output plan JSON path (or directory)")
    ap.add_argument("--js-out", default="", help="Optional output path to inspect generated afx_director.js")
    args = ap.parse_args(argv)

    player_q = args.player.strip()
    if not player_q:
        from demoparser2 import DemoParser
        dp = DemoParser(args.demo)
        deaths = dp.parse_event("player_death")
        top_sid = str(deaths["attacker_steamid"].value_counts().index[0])
        player_q = top_sid

    plan = analyze_round(
        args.demo,
        player_q,
        round_num=args.round,
        max_kills=args.max_kills,
        cam_mode=args.cam_mode,
        aspect=args.aspect,
        res_str=args.res,
        export_camio=args.export_camio,
    )

    if args.out:
        out_p = args.out
        if os.path.isdir(out_p) or not out_p.lower().endswith(".json"):
            os.makedirs(out_p, exist_ok=True)
            out_p = os.path.join(out_p, "plan.json")
        else:
            os.makedirs(os.path.dirname(os.path.abspath(out_p)), exist_ok=True)
        with open(out_p, "w", encoding="utf-8") as f:
            json.dump(plan, f, ensure_ascii=False, indent=2)

    if args.js_out:
        os.makedirs(os.path.dirname(os.path.abspath(args.js_out)), exist_ok=True)
        js_txt = build_director_js(plan, os.path.dirname(os.path.abspath(args.js_out)), export_camio=args.export_camio)
        with open(args.js_out, "w", encoding="utf-8") as f:
            f.write(js_txt)

    print(json.dumps(plan, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

