"""读取剪辑表的精确结构，或从本地视频像素变化寻找需要人工确认的切点与亮暗过渡。"""
from __future__ import annotations

import argparse
from collections import Counter
import json
import math
from pathlib import Path
from statistics import median


def distribution(lengths):
    return dict(count=len(lengths), median_seconds=round(median(lengths), 4),
                mean_seconds=round(sum(lengths)/len(lengths), 4),
                under_half_second=sum(x < .5 for x in lengths),
                at_least_two_seconds=sum(x >= 2 for x in lengths))


def exact(data):
    total = data["frames"]
    cuts = []
    lengths, roles, times, grades, entrances = [], Counter(), Counter(), Counter(), Counter()
    pos = 0
    for index, c in enumerate(data["cuts"], 1):
        first, end = c["keys"][0][0], c["keys"][-1][0]
        if type(first) is not int or type(end) is not int or first != pos or end <= first:
            raise ValueError("剪辑表的范围无效")
        name = c["src"]
        kind = "pov" if name.endswith("_pov") else ("cam" if name.endswith("_cam") else "unknown")
        grade, entry = c.get("grade", "base"), c.get("enter", "cut")
        roles[kind] += 1
        times[kind] += end-first
        grades[grade] += 1
        entrances[entry] += 1
        pos = end
        lengths.append((end-first)/60)
        cuts.append(dict(shot=index, start=first, stop=end, kind=kind, grade=grade, enter=entry,
                         exit=c.get("exit", "cut"), depth_effect=bool(c.get("lens", 0)),
                         alternate_sound=c.get("sound", name) != name))
    if pos != total or not cuts:
        raise ValueError("剪辑表总帧数不一致")
    return dict(method="edit", frames=total, fps=60, seconds=total/60,
                shots=distribution(lengths), by_type=roles, frames_by_type=times,
                grades=grades, entrances=entrances,
                by_time_percent={k: round(v*100/total, 3) for k, v in times.items()},
                beat_events=len(data.get("events", [])), cuts=cuts)


def adaptive_peaks(measures, gap, threshold):
    """局部运动作为变化基准。短暂全亮、全暗区间只给一个过渡候选。"""
    import numpy as np
    from scipy.ndimage import median_filter, maximum_filter1d
    from scipy.signal import find_peaks
    times, color, difference, structure, levels = np.asarray(measures).T
    dt = float(np.median(np.diff(times)))
    span = 2*max(1, round(.115/dt))+1
    change = .40*color + .25*difference + .35*np.minimum(structure, 1.)
    baseline = median_filter(change, size=span, mode="nearest")
    relative = np.clip(.65*change/(baseline+.15), .25, 1.25)
    value = change*relative*np.minimum(color/.22, 1.)
    dark = (levels < 10) | (levels > 226)
    peaks = find_peaks(value, distance=max(1, round(gap/dt)),
                       height=threshold, prominence=.05)[0]
    near = maximum_filter1d(dark.astype(int), size=2*max(1, round(.1/dt))+1)
    result = [dict(time=round(float(times[i]), 6), score=round(float(value[i]), 5),
                   kind="change") for i in peaks if not near[i]]
    edges = np.flatnonzero(np.diff(np.r_[False, dark, False].astype(int))).reshape(-1, 2)
    for i, j in edges:
        if j-i >= 2 and i > 0 and j < len(times) and times[j]-times[i] <= 1.:
            result.append(dict(time=round(float(times[(i+j)//2]), 6), score=None, kind="fade"))
    return sorted(result, key=lambda r: r["time"])


def candidates(path, threshold=.40, gap=.085, start=0., duration=None):
    import av
    import cv2 as cv
    if (not 0 < threshold < 1 or not 0 < gap <= 5 or not math.isfinite(start) or start < 0
            or duration is not None and (not math.isfinite(duration) or duration <= 0)):
        raise ValueError("变化阈值、间隔、起点或时长无效")
    cv.setNumThreads(1)
    last = None
    previous_time = None
    measures, transitions = [], []
    with av.open(str(path.resolve(strict=True))) as video:
        stream = video.streams.video[0]
        stream.codec_context.thread_count = 3
        origin = float((stream.start_time or 0)*stream.time_base)
        if start > 0:
            video.seek(int((start+origin)/float(stream.time_base)), stream=stream, backward=True)
        count = 0
        end = start
        for f in video.decode(stream):
            if f.pts is None or f.is_corrupt:
                raise ValueError("视频缺少显示时间戳或有坏帧")
            t = float(f.pts*f.time_base)-origin
            if t < start-1.e-7:
                continue
            if duration is not None and t >= start+duration-1.e-7:
                break
            if previous_time is not None and t <= previous_time:
                raise ValueError("视频时间戳未递增")
            period = float(f.duration*f.time_base) if f.duration else (
                t-previous_time if previous_time is not None else 1/float(stream.average_rate or 30))
            previous_time, end = t, t+period
            im = f.reformat(width=144, height=80, format="bgr24", threads=1).to_ndarray()[8:72]
            gray = cv.cvtColor(im, cv.COLOR_BGR2GRAY)
            level = cv.mean(gray)[0]
            hist = cv.calcHist([im], [0, 1, 2], None, [8]*3, [0, 256]*3)
            cv.normalize(hist, hist, 1., 0, cv.NORM_L1)
            small = cv.resize(gray, (48, 24), interpolation=cv.INTER_AREA)
            score = changed = structural = 0.
            if last is not None:
                pixel = sum(cv.mean(cv.absdiff(last[0], im))[:3])/(3*255)
                color = cv.compareHist(last[1], hist, cv.HISTCMP_BHATTACHARYYA)
                score = .4*pixel+.6*color
                changed = float((cv.absdiff(last[2], gray) > 8).mean())
                structural = 1.-float(cv.matchTemplate(last[3], small, cv.TM_CCOEFF_NORMED)[0, 0])
            measures.append((t, score, changed, structural, level))
            mode = "bright" if level > 226 else "dark" if level < 10 else None
            if mode:
                if transitions and transitions[-1]["type"] == mode and abs(transitions[-1]["stop"]-t) < .001:
                    transitions[-1]["stop"] = end
                    transitions[-1]["frames"] += 1
                else:
                    transitions.append(dict(type=mode, start=t, stop=end, frames=1))
            last = im, hist, gray, small
            count += 1
    if count < 2:
        raise ValueError("取段内不足两帧")
    peaks = adaptive_peaks(measures, gap, threshold)
    edges = [start]+[v["time"] for v in peaks]+[end]
    return dict(method="candidates", threshold=threshold, gap=gap, decoded=count, start=start,
                stop=end, candidate_intervals=distribution([b-a for a, b in zip(edges, edges[1:])]),
                boundaries=peaks, light_changes=transitions,
                review="像素变化只作候选。逐一排除快速转向、闪光与遮挡，另查慢叠化。")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--edit", type=Path)
    src.add_argument("--video", type=Path)
    p.add_argument("--threshold", type=float, default=.40)
    p.add_argument("--gap", type=float, default=.085)
    p.add_argument("--start", type=float, default=0.)
    p.add_argument("--duration", type=float)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    if a.edit and (a.start or a.duration is not None):
        p.error("区间参数只用于视频扫描")
    if a.output.exists():
        raise FileExistsError(a.output)
    result = exact(json.loads(a.edit.read_bytes())) if a.edit else candidates(
        a.video, a.threshold, a.gap, a.start, a.duration)
    a.output.parent.mkdir(exist_ok=True, parents=True)
    with a.output.open("x", encoding="utf8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(json.dumps({k: v for k, v in result.items() if k not in ("cuts", "boundaries", "light_changes")},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
