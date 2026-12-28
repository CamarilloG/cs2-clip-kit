"""把同一版本的像素切点和精确时间线逐个对照，保留误报和漏报位置。"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path


def compare(truth, detection, tolerance=2):
    if truth.get("method") != "edit" or detection.get("method") != "candidates":
        raise ValueError("请提供精确结构和视频扫描结果")
    fps = truth["fps"]
    if not fps > 0 or not isinstance(tolerance, int) or tolerance < 0:
        raise ValueError("帧率或容差无效")
    start, stop = detection["start"], detection["stop"]
    if (not 0 <= start < stop or stop*fps > truth["frames"]+1
            or not math.isfinite(stop)):
        raise ValueError("扫描范围超出剪辑表，请确认版本")
    # 取段的第一帧没有可比较的前帧。边界必须在实际可见的窗口内部。
    expected = [s["start"] for s in truth["cuts"] if start*fps+1e-5 < s["start"] < stop*fps-1e-5]
    items = [x["time"] for x in detection["boundaries"]]
    if (sorted(expected) != expected or sorted(items) != items
            or any(not start <= t < stop for t in items)):
        raise ValueError("切点未按时间排序或超出扫描范围")
    found = [round(t*fps) for t in items]
    # 有序一对一匹配，优先最早可行点，防止连续的两个候选重复命中同一切点。
    i = j = 0
    hits, missed, extra = [], [], []
    while i < len(expected) and j < len(found):
        diff = found[j]-expected[i]
        if diff < -tolerance:
            extra.append(found[j])
            j += 1
        elif diff > tolerance:
            missed.append(expected[i])
            i += 1
        else:
            hits.append(dict(expected=expected[i], observed=found[j], delta=diff))
            i += 1
            j += 1
    extra.extend(found[j:])
    missed.extend(expected[i:])
    metrics = dict(reference=len(expected), detected=len(found), matches=len(hits),
                   missed=len(missed), extra=len(extra),
                   precision=round(len(hits)/len(found), 5) if found else None,
                   recall=round(len(hits)/len(expected), 5) if expected else None)
    return dict(fps=fps, start=start, stop=stop, tolerance_frames=tolerance, counts=metrics,
                pairs=hits, missed_frames=missed, extra_frames=extra)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--truth", type=Path, required=True)
    ap.add_argument("--scan", type=Path, required=True)
    ap.add_argument("--tolerance", type=int, default=2)
    ap.add_argument("--output", type=Path, required=True)
    args = ap.parse_args()
    result = compare(json.loads(args.truth.read_bytes()), json.loads(args.scan.read_bytes()),
                     args.tolerance)
    args.output.parent.mkdir(exist_ok=True, parents=True)
    with args.output.open("x", encoding="utf8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(json.dumps(result["counts"], ensure_ascii=False))


if __name__ == "__main__":
    main()
