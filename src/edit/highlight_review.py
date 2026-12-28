"""生成离线复盘页。回看只引用通过审核的实际录制，雷达使用 Demo 自带的坐标。"""
from __future__ import annotations

from collections import defaultdict
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess

import radar_maps
from highlight_capture import reverse_take
from highlight_qc import check_shot, probe, FFMPEG
from highlight_timeline import FPS, source_frame


def prepare_replays(root, items, tl, requests, approved, **opts):
    result = []
    for key, match, c, main in items:
        for request in sorted(requests):
            if not request.startswith(key + "_k"):
                continue
            index = int(request.split("_k")[1])
            alt = reverse_take(root, key, match, c, index, **opts)
            clip, event = next((v, e) for v in tl["clips"] if v["key"] == key
                               for e in v["events"] if e["kind"] == "kill" and e["count"] == index)
            # 两个视角取同一动作，固定为原速。切掉对手阵亡之后的观战切换。
            first = max(clip["start"], event["frame"] - 4 * FPS)
            # 观战在死亡前可能提前切第三人称。对手侧提前三帧结束，主视角继续交代结果。
            last = event["frame"] - 3
            end = min(clip["end"], event["frame"] + 46)
            src = source_frame(alt, event["tick"]) - (event["frame"] - first)
            stop = src + last - first
            if not 0 <= src < stop <= alt["frames"] or last - first < FPS // 2:
                raise ValueError(f"{request} 对手镜头长度不足")
            video = Path(alt["beauty"])
            qc = check_shot(alt["metrics"], src/FPS, stop/FPS, "reverse")
            # 等待期间对手可能尚未入画。只因人物覆盖不足被拒时，独立检查交手前一秒。
            if qc["reasons"] == ["人物覆盖不足"] and stop - src > FPS:
                short = check_shot(alt["metrics"], (stop-FPS)/FPS, stop/FPS, "reverse")
                if not short["reasons"]:
                    first, src = last - FPS, stop - FPS
                    qc = dict(short, original_rejection=qc)
            with video.open("rb") as handle:
                digest = hashlib.file_digest(handle, "sha256").hexdigest()
            token = f"{request}-{digest[:16]}-{src}-{stop}"
            if not qc["reasons"] and token in (approved or []):
                qc["status"] = "approved"
            result.append(dict(id=request, key=key, index=index, tick=event["tick"],
                               start=first, end=end, reverse_end=last, src=src, status=qc["status"],
                               qc=qc, token=token, video=str(video), sha256=digest))
            print(request, qc["status"], qc["reasons"], token, flush=True)
    return result


def _approved_video(dest, row):
    path = Path(row["video"])
    with path.open("rb") as handle:
        if hashlib.file_digest(handle, "sha256").hexdigest() != row["sha256"]:
            raise ValueError("复核后回看文件已发生变化")
    count = row["reverse_end"] - row["start"]
    target = dest / (row["id"] + ".mp4")
    subprocess.run([FFMPEG, "-v", "error", "-nostdin", "-n", "-xerror", "-threads", "2",
                    "-ss", f'{row["src"]/FPS:.8f}', "-i", str(path), "-frames:v", str(count),
                    "-vf", "scale=1280:720:flags=lanczos", "-an", "-c:v", "libx264",
                    "-threads", "4", "-preset", "veryfast", "-crf", "16",
                    "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(target)], check=True)
    if int(probe(target)["video"]["nb_frames"]) != count:
        raise ValueError("回看帧数不一致")
    return {**{k: row[k] for k in ("key", "index", "tick", "start", "end", "reverse_end")},
            "file": target.name}


def _radar(dest, tl, items):
    """仅解析实际入片区间。取当前帧及之前的快照，不用未来坐标做插值。"""
    from demoparser2 import DemoParser

    sources = {k: m for k, m, _, _ in items}
    maps, tracks = {}, {}
    groups = defaultdict(list)
    for i, clip in enumerate(tl["clips"]):
        m = sources[clip["key"]]
        name = m["map"]
        if name not in radar_maps.OVERVIEW:
            continue
        src = radar_maps.find_radar(name)
        if not src:
            continue
        if name not in maps:
            shutil.copyfile(src, dest / src.name)
            maps[name] = src.name
        n = clip["end"] - clip["start"]
        samples = {f: math.floor(clip["tick0"] + f * (clip["tick1"] - clip["tick0"]) / n)
                   for f in range(0, n, 4)}
        # 死亡事件前后各补一个样点，避免近邻采样让人数短时间滞后。
        for e in clip["events"]:
            where = e["frame"] - clip["start"]
            if where > 0:
                samples[where-1] = e["tick"] - 1
            samples[where] = e["tick"]
        groups[m["demo"]].append((i, clip, m, samples))
    for demo, portions in groups.items():
        ticks = sorted({t for _, _, _, samples in portions for t in samples.values()})
        frame = DemoParser(demo).parse_ticks(["team_num", "is_alive", "X", "Y"], ticks=ticks)
        live = defaultdict(list)
        for p in frame.itertuples(index=False):
            if not p.is_alive or p.team_num not in (2, 3) or not math.isfinite(p.X + p.Y):
                continue
            live[p.tick].append((str(p.steamid), int(p.team_num), p.X, p.Y))
        for i, clip, m, samples in portions:
            side = 2 if clip["side"] == "T" else 3
            trace = []
            for f, tick in sorted(samples.items()):
                dots = []
                for sid, team, x, y in live[tick]:
                    px, py = radar_maps.to_px(m["map"], x, y, 1024)
                    color = 0 if sid == m["sid"] else (1 if team == side else 2)
                    dots.append([color, round(px, 1), round(py, 1)])
                trace.append([f, dots])
            tracks[i] = dict(map=maps[m["map"]], trace=trace)
    return tracks


def review_page(dest, tl, items, report, replays=(), comparisons=None):
    dest = Path(dest)
    alt = [_approved_video(dest, row) for row in replays if row["status"] == "approved"]
    data = dict(timeline=tl, videos=report["videos"], replays=alt, radar=_radar(dest, tl, items),
                comparisons=comparisons or [])
    write_page(dest, data)
    return data


def write_page(dest, data, batches=None):
    if batches:
        data = dict(data, batches=[[title, Path(os.path.relpath(folder / "index.html", dest)).as_posix()]
                                   for title, folder in batches.items()])
    # 玩家昵称等来自 Demo 的文本一律用 textContent 显示。
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", r"\u003c")
    template = Path(__file__).with_name("highlight_review.html").read_text(encoding="utf8")
    (dest / "index.html").write_text(template.replace("@@REVIEW_DATA@@", payload), encoding="utf8")


def compare_grades(dest, tl, items):
    """抽原始片段对比同一套 LUT。两侧共用帧、分辨率、编码和切点，均无字幕和额外动效。"""
    import tempfile
    from highlight_render import _grade
    takes = {k: t for k, m, c, t in items}
    comparisons = []
    for i, chapter in enumerate(tl["chapters"]):
        key = chapter["key"]
        candidates = [v for v in tl["clips"] if v["key"] == key]
        c = max(candidates, key=lambda v: (sum(e["kind"] == "kill" for e in v["events"]),
                                           v["end"] - v["start"]))
        count = min(c["end"] - c["start"], FPS * 6)
        style = ("cool-film", "vivid")[i % 2]
        label = "冷色电影" if style == "cool-film" else "鲜明"
        uri = f"ab_{key}"
        with tempfile.TemporaryDirectory(dir=dest) as tmp:
            work = Path(tmp)
            lut = _grade(style, work)
            out = [dest / f"{uri}_{j}.mp4" for j in range(2)]
            cmd = [FFMPEG, "-nostdin", "-v", "error", "-xerror", "-n", "-threads", "2",
                   "-ss", f'{c["src"]/FPS:.8f}', "-i", str(Path(takes[key]["beauty"]).resolve()),
                   "-filter_complex_threads", "2", "-filter_complex",
                   f"[0:v]trim=end_frame={count},setpts=PTS-STARTPTS,scale=1280:720:flags=lanczos,"
                   f"split=2[a][in];[in]{lut}setsar=1[b]"]
            for j, source in enumerate(("[a]", "[b]")):
                cmd += ["-map", source, "-an", "-threads", "3", "-c:v", "libx264",
                        "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p", str(out[j].resolve())]
            subprocess.run(cmd, cwd=work, check=True)
            if any(int(probe(p)["video"]["nb_frames"]) != count for p in out):
                raise ValueError(f"{key} 调色对照缺帧")
        comparisons.append(dict(id=f"{uri}_{style}", title=key.upper().replace("R", " R"),
                                seconds=count/FPS, items=[dict(file=out[0].name, label="原色"),
                                                          dict(file=out[1].name, label=label)]))
    return comparisons
