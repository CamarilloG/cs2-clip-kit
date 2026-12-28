"""按亮度和边缘细节从动作附近挑选静帧，避开部分闪白和暗场。只截取本机真实视频。"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import re

import av
import cv2 as cv
import numpy as np


def measure(frame, shift):
    small = cv.resize(frame, (224, 126), interpolation=cv.INTER_AREA)
    core = cv.cvtColor(small[16:-16, 14:-14], cv.COLOR_BGR2GRAY)
    mean = float(core.mean())
    edge = math.log1p(cv.Laplacian(core, cv.CV_32F).var())
    clipped = np.mean((core > 225) | (core < 12))
    return round(float(.62*edge-abs(mean-105)/52-6*clipped-abs(shift+4)*.022), 5)


def pick(movie, at, n):
    offsets = {-18, -12, -8, -5, -3, 0, 4, 8, 12}
    targets = {at+k for k in offsets if 0 <= at+k < n}
    best = None
    with av.open(str(movie)) as media:
        video = media.streams.video[0]
        video.codec_context.thread_count = 2
        if min(targets) > 60:
            media.seek(int((min(targets)-1)/60/video.time_base), stream=video, backward=True)
        for frame in media.decode(video):
            pos = round(frame.pts*frame.time_base*60)
            if pos > max(targets):
                break
            if pos in targets:
                im = frame.reformat(width=960 if frame.width >= 960 else frame.width,
                                    height=540 if frame.width >= 960 else frame.height,
                                    format="bgr24", threads=1).to_ndarray()
                score = measure(im, pos-at)
                if best is None or score > best[0]:
                    best = (score, pos, im)
    if not best:
        raise ValueError("未找到有效帧")
    return best


def covers(out):
    book = json.loads((out/"moments.json").read_bytes())
    folder = out/"媒体"/"封面"
    folder.mkdir(exist_ok=False)
    cv.setNumThreads(1)
    rows = {}
    for group in book["groups"]:
        for item in [*group["points"], group]:
            key = item["id"]
            if not re.fullmatch(r"(ch|p)[0-9]+", key):
                raise ValueError("无效片段编号")
            at = (item["frame"] if item is not group else group["points"][0]["frame"])-item["start"]
            score, pos, image = pick(out/"片段"/key/"clip.mp4", at, item["stop"]-item["start"])
            ok, encoded = cv.imencode(".jpg", image, [cv.IMWRITE_JPEG_QUALITY, 92])
            if not ok:
                raise ValueError("封面编码失败")
            with (folder/(key+".jpg")).open("xb") as f:
                f.write(encoded.tobytes())
            rows[key] = dict(frame=pos, shift=pos-at, score=score)
    with (folder/"covers.json").open("x", encoding="utf8") as f:
        json.dump(rows, f, indent=2)
    print("真实静帧", len(rows), "个，仍需抽看主体、动作与剧透情况")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    covers(parser.parse_args().directory)
