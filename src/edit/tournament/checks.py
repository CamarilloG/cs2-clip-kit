"""逐帧核验赛事版。下方字幕带只在实际标注的时间、行范围内允许亮度变化。"""
from __future__ import annotations

import hashlib
import av
import cv2 as cv
import numpy as np


def border_luma(y, pad, has_label):
    """字幕在下边距中央，单独计算其两侧亮度。保留完整下边距亮度供复查。"""
    top = cv.mean(y[2:pad-4:3, ::4])[0]
    lower = y[len(y)-pad+4:-2]
    whole = cv.mean(lower[::3, ::4])[0]
    if not has_label:
        return max(top, whole), whole
    n = max(1, len(lower)//4)
    return max(top, cv.mean(lower[:n:2, ::4])[0], cv.mean(lower[-n::2, ::4])[0]), whole


def video_stats(path, edit):
    from verify import spans

    cv.setNumThreads(1)
    starts = {c.start for c in edit.cuts}
    labels = np.zeros(edit.frames, dtype=bool)
    native = np.zeros(edit.frames, dtype=bool)
    for c in edit.cuts:
        native[c.start:c.stop] = bool(c.data.get("full_frame") and c.data.get("program"))
        label = c.data.get("label")
        if label:
            labels[max(c.start, label["start"]):min(c.stop, label["end"])] = True
    pts, levels, motion, edges, full = [], [], [], [], []
    prev = None
    with av.open(str(path)) as source:
        stream = source.streams.video[0]
        stream.codec_context.thread_count = 3
        width, height = stream.width, stream.height
        if width*9 != height*16 or width % 2:
            raise ValueError("成片宽高比例不符")
        pad = (height - 2*round(width*424/1920))//2
        for i, frame in enumerate(source.decode(video=0)):
            if frame.is_corrupt or frame.pts is None or i >= edit.frames:
                raise ValueError(f"视频帧损坏或时间轴异常 {i}")
            pts.append(float(frame.pts*frame.time_base)-i/60)
            p = frame.planes[0]
            if frame.format.name != "yuv420p":
                raise ValueError("成片需为 yuv420p")
            y = np.ndarray((height, width), np.uint8, buffer=p, strides=(p.line_size, 1))
            sample = y[pad+2:height-pad-2:4, ::4]
            levels.append(cv.mean(sample)[0])
            edge, raw = border_luma(y, pad, labels[i])
            if not native[i]:
                edges.append(edge)
                full.append(raw)
            motion.append(255. if i in starts else cv.mean(cv.absdiff(sample, prev))[0])
            prev = sample.copy()
    if len(pts) != edit.frames:
        raise ValueError(f"解码帧数错误 {len(pts)} / {edit.frames}")
    return dict(width=width, height=height, frames=len(levels),
                max_pts_error_ms=round(float(np.max(np.abs(pts)))*1000, 5),
                bar_max=round(max(edges, default=0.), 2), bottom_including_text=round(max(full, default=0.), 2),
                full_frame_count=int(native.sum()), bar_frames=len(edges),
                label_frames=int(labels.sum()), dark=spans(np.array(levels)<21, 4),
                bright=spans(np.array(levels)>215, 3), freeze=spans(np.array(motion)<.12, 9),
                luma_percentiles=np.round(np.percentile(levels, [1, 10, 50, 90, 99]), 1).tolist())


def with_gain(score):
    """按成片秒数平滑调节音乐电平，保持采样时间和音高。"""
    def apply(data, base):
        result = score(data, base)
        points = data.get("music_gain", [])
        if not points:
            return result
        xy = np.asarray(points, dtype=float)
        if (xy.ndim != 2 or xy.shape[1] != 2 or not np.isfinite(xy).all()
                or (np.diff(xy[:,0]) <= 0).any() or xy[0,0] < 0
                or xy[-1,0] > len(result)/48000 or np.max(xy[:,1])>0
                or np.min(xy[:,1]) < -60):
            raise ValueError("音乐音量曲线无效")
        for i in range(0,len(result),48000):
            chunk = result[i:i+48000]
            db = np.interp((i+np.arange(len(chunk)))/48000, xy[:,0], xy[:,1])
            chunk *= np.power(10., db/20.).astype("f")[:,None]
        return result

    return apply


def with_beds(sound):
    """原速铺设场馆、解说或收音的连续片段。所有外加声音走与配乐相同的散列检查。"""
    original = sound.location_audio

    def mix(edit):
        import venue
        decode = sound.decode_audio
        try:
            sound.decode_audio = venue.room_decoder(decode, edit)
            result = original(edit)
        finally:
            sound.decode_audio = decode
        beds = edit.data.get("beds", [])
        for item in beds:
            path = edit.base / item["file"]
            with path.open("rb") as f:
                if hashlib.file_digest(f, "sha256").hexdigest() != item["sha256"]:
                    raise ValueError(f"场馆收音来源不符 {path}")
            at, start, n = (round(item[k]*sound.SR) for k in ("at", "start", "length"))
            if min(at, start)<0 or n<=0 or at+n>len(result):
                raise ValueError("现场收音越界")
            x = sound.decode_audio(path)[start:start+n].copy()
            if len(x) != n:
                raise ValueError("现场收音长度不足")
            sound.fade(x, *item["fade"])
            result[at:at+n] += x * sound.gain(item["db"])
        return result

    return mix
