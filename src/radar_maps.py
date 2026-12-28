"""CS2 常见竞技地图雷达底图坐标映射（世界坐标 -> 像素坐标）与本地底图查找。"""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# (pos_x, pos_y, scale) —— 对应 1024x1024 标准雷达概览图
OVERVIEW: dict[str, tuple[float, float, float]] = {
    "de_mirage": (-3230.0, 1713.0, 5.0),
    "de_inferno": (-2087.0, 3870.0, 4.9),
    "de_dust2": (-2476.0, 3239.0, 4.4),
    "de_nuke": (-3453.0, 2887.0, 7.0),
    "de_ancient": (-2953.0, 2164.0, 5.0),
    "de_anubis": (-2796.0, 3328.0, 5.22),
    "de_overpass": (-4831.0, 1781.0, 5.2),
    "de_train": (-2308.0, 2078.0, 4.082),
    "de_cache": (-2000.0, 3250.0, 5.5),
}


def radar_dirs() -> list[Path]:
    dirs: list[Path] = []
    custom = os.environ.get("CS2_RADAR_DIR")
    if custom:
        dirs.append(Path(custom))
    dirs.append(ROOT / "assets" / "radars")
    return dirs


def find_radar(map_name: str) -> Path | None:
    for folder in radar_dirs():
        candidate = folder / f"{map_name}.png"
        if candidate.is_file():
            return candidate
    return None


def to_px(map_name: str, x: float, y: float, size: int = 1024) -> tuple[float, float]:
    px, py, sc = OVERVIEW[map_name]
    k = size / 1024.0
    return (x - px) / sc * k, (py - y) / sc * k
