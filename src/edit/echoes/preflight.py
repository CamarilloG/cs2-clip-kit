"""逐镜检查机位能否看见构图中心，必要时保持视点不变并旋转整条相机轨道。"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import numpy as np

if __package__:
    from .capture import trajectory
else:
    from capture import trajectory


class Triangles:
    """原生 .tri 文件为小端 float32，使用三角形边界盒剔除远处场景。"""

    def __init__(self, path):
        self.tri = np.memmap(path, "<f4", "r").reshape(-1, 3, 3)
        self.lo = self.tri.min(1)
        self.hi = self.tri.max(1)

    def local(self, center, radius):
        ids = np.all((self.lo < center + radius) & (self.hi > center - radius), axis=1)
        return SightLines(self.tri[ids])


class SightLines:
    def __init__(self, tri):
        self.v = tri[:, 0]
        self.e = tri[:, 1] - self.v
        self.f = tri[:, 2] - self.v
        self.lo = tri.min(1)
        self.hi = tri.max(1)

    def blocked(self, a, b):
        # 起点往相机后方多留 8 单位，减少前景擦边穿墙。
        d = b - a
        dist = max(np.linalg.norm(d), 1.0)
        start = a - d * (8.0/dist)
        end = b - d * (min(3.0/dist, .15))
        ids = np.ones(len(self.v), bool)
        for dim in (0, 1, 2):
            ids &= self.lo[:, dim] < max(start[dim], end[dim]) + 1e-3
            ids &= self.hi[:, dim] > min(start[dim], end[dim]) - 1e-3
        idx = np.flatnonzero(ids)
        if not idx.size:
            return False
        e, f = self.e[idx], self.f[idx]
        u = start - self.v[idx]
        p = np.cross(end - start, f)
        q = np.cross(u, e)
        det = np.einsum("ij,ij->i", e, p)
        valid = np.abs(det) > 1e-6
        div = np.where(valid, det, 1)
        s = np.einsum("ij,ij->i", u, p) / div
        t = q @ (end - start) / div
        h = np.einsum("ij,ij->i", f, q) / div
        return bool(np.any(valid & (s >= 0) & (t >= 0) & (s+t <= 1) & (h > 0) & (h < 1)))

    def score(self, path, *, fail_fast=False):
        frames = np.linspace(0, len(path)-1, min(35, len(path)), dtype=int)
        misses = []
        for i in frames:
            if self.blocked(path[i, :3], path[i, 3:6]):
                misses.append(int(i))
                if fail_fast:
                    break
        return misses


def options():
    for scale in (1.0, .84, .68, .54):
        for da in (0, 12, -12, 25, -25, 40, -40, 60, -60, 90, -90, 120, -120, 150, -150, 180):
            for dz in (0, 23, -17, 52, 130):
                yield abs(da)*.66 + abs(1-scale)*115 + abs(dz)*.61, da, scale, dz


def solve(geo, keys, adjust=True):
    """按构图偏移量从小到大尝试。无解则保留原始轨道，显式输出需人工处理的采样点。"""
    a = np.array(keys, dtype=float)
    start, end = int(a[0, 0]), int(a[-1, 0])
    target = a[:, 4:7]
    offsets = a[:, 1:4]-target
    size = np.max(np.linalg.norm(offsets, axis=1))
    center = np.mean(target, axis=0)
    reach = np.max(abs(target-center), axis=0) + size + np.array([32, 32, 160])
    sight = geo.local(center, reach)
    misses = sight.score(np.array(trajectory(keys, start, end)))
    if not misses or not adjust:
        return keys, {"blocked": misses}
    for cost, da, scale, dz in sorted(options()):
        if cost == 0:
            continue
        angle = math.radians(da)
        c, s = math.cos(angle), math.sin(angle)
        mat = np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])
        x = a.copy()
        x[:, 1:4] = target + scale * offsets @ mat.T + np.array([0, 0, dz])
        # 优先检查最差的时刻。通过后仍按整个镜头的曲线复核。
        if any(sight.blocked(row[1:4], row[4:7]) for row in x[::2]):
            continue
        candidate = [[int(y[0]), *y[1:].round(3)] for y in x]
        if not sight.score(np.array(trajectory(candidate, start, end)), fail_fast=True):
            return candidate, {"blocked": [], "original": misses, "yaw": da, "scale": scale, "lift": dz}
    return keys, {"blocked": misses}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("plan", type=Path)
    ap.add_argument("geometry", type=Path)
    ap.add_argument("destination", type=Path)
    ap.add_argument("--adjust", action="store_true")
    args = ap.parse_args()
    items = json.loads(args.plan.read_bytes())
    for game_map in sorted({p["map_name"] for p in items}):
        if Path(game_map).name != game_map:
            raise ValueError("地图名无效")
        geo = Triangles(args.geometry/(game_map+".tri"))
        for p in items:
            if p["map_name"] != game_map:
                continue
            report = []
            for i, keys in enumerate(p["cameras"]):
                p["cameras"][i], row = solve(geo, keys, args.adjust)
                report.append(row)
                if row.get("original") or row["blocked"]:
                    print(p["id"], i, row, flush=True)
            p["sight_check"] = report
        del geo
    with args.destination.open("x", encoding="utf8") as f:
        json.dump(items, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
