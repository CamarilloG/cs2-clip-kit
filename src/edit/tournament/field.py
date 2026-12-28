"""全画幅现场段直接以 YUV 4:2:0 读取、变速和编码，避免转播标识二次缩放。"""
from __future__ import annotations

import math
import av
import cv2 as cv
import numpy as np

import styling


class PlaneReader:
    """只按显示时刻取相邻帧。时间戳不连续时保留错误位置。"""
    def __init__(self, source, first):
        self.file = av.open(str(source.movie))
        s = self.file.streams.video[0]
        s.codec_context.thread_count = 3
        self.rate = source.fps
        tick = first / self.rate / float(s.time_base)
        self.file.seek(max(0, int(tick)-2), stream=s, backward=True)
        self.it = self.file.decode(video=0)
        self.frames = {}

    def planes(self, index):
        if index in self.frames:
            return self.frames[index]
        for raw in self.it:
            at = round(float(raw.pts * raw.time_base)*self.rate)
            if at < index:
                continue
            if at != index or raw.format.name != "yuv420p" or raw.is_corrupt:
                raise ValueError(f"转播原画时间或格式异常 {at} / {index}")
            planes = [np.ndarray((p.height, p.width), np.uint8, buffer=p, strides=(p.line_size, 1))
                      for p in raw.planes]
            self.frames[index] = planes
            if len(self.frames)>3:
                self.frames.pop(next(iter(self.frames)))
            return planes
        raise EOFError(index)


def label(frame, spec, pos):
    """短暂显示选手与回合。定位在回放记分板下方、选手摄像机左侧。"""
    p = pos - spec["start"]
    level = min(styling.smooth((p+1)/11), styling.smooth((spec["end"]-pos)/13))
    if level <= 0:
        return
    y = 908
    x = 358 - round(14*(1-level))
    x -= x%2
    title = styling.glyph(spec["player"],"arialbd.ttf",93,7)
    detail = styling.glyph(spec["detail"],"consolab.ttf",55,5)
    w = max(266, min(304, math.ceil(max(title.shape[1],detail.shape[1])/6)*2+60))
    canvas = np.empty((94,w,3),np.uint8)
    canvas[:] = (22,15,14)
    cv.rectangle(canvas,(0,0),(6,93),styling.RED,-1)
    for mask,cy,shade in [(title,32,styling.WHITE),(detail,68,styling.SILVER)]:
        width = min(w-56, round(mask.shape[1]/3))
        styling.stamp(canvas,mask,27+width/2,cy,width,shade,1,styling.smooth((p+2)/12))
    mark = av.VideoFrame.from_ndarray(canvas, format="bgr24").reformat(
        format="yuv420p",dst_colorspace=av.video.reformatter.Colorspace.ITU709,threads=1)
    for i, (src, dst) in enumerate(zip(mark.planes,frame.planes)):
        scale = 2 if i else 1
        box = plane(dst)[y//scale:(y+94)//scale, x//scale:(x+w)//scale]
        cv.addWeighted(box,1-.88*level,plane(src),.88*level,0,dst=box)


def plane(p):
    return np.ndarray((p.height,p.width),np.uint8,buffer=p,strides=(p.line_size,1))


def shots(edit, cut, state):
    s = edit.sources[cut.src]
    ids = s.seconds(cut.ticks)*s.fps
    reader = PlaneReader(s, int(ids[0]))
    impacts = {e["frame"] for e in edit.events}
    try:
        for i, idx in enumerate(ids):
            now = cut.start+i
            _,_,_,flash,effect,amt = state(cut,i)
            # 保留事件当帧的 HUD 字形和字幕。慢速时做双帧插值。
            if now in impacts or cut.speed[i] > .92:
                idx = round(idx)
            first = math.floor(idx)
            weight = idx-first
            left = reader.planes(first)
            right = reader.planes(first+1) if weight>.045 else None
            frame = av.VideoFrame(1920,1080,"yuv420p")
            for j,p in enumerate(frame.planes):
                v = plane(p)
                if right is None:
                    np.copyto(v,left[j])
                else:
                    cv.addWeighted(left[j],1-weight,right[j],weight,0,dst=v)
                if flash and not j:
                    cv.convertScaleAbs(v,alpha=1+.13*flash,beta=flash*5,dst=v)
                if effect in ("fade","white"):
                    anchor = (235 if effect=="white" else 16) if j==0 else 128
                    a = styling.smooth(math.sqrt(amt)) if effect=="fade" else amt
                    cv.convertScaleAbs(v,alpha=1-a,beta=anchor*a,dst=v)
            if cut.data.get("label"):
                label(frame, cut.data["label"], now)
            if cut.data.get("cards"):
                img = frame.to_ndarray(format="bgr24",src_colorspace=av.video.reformatter.Colorspace.ITU709)
                for title in cut.data["cards"]:
                    styling.main_title(img,title,now)
                frame = av.VideoFrame.from_ndarray(img,format="bgr24").reformat(
                    format="yuv420p",dst_colorspace=av.video.reformatter.Colorspace.ITU709,threads=2)
            frame.pts = i
            yield frame
    finally:
        reader.file.close()


def encode(render):
    original = render._encode_one

    def output(edit, cut, dest, width, crf, tmp):
        if not cut.data.get("full_frame"):
            return original(edit, cut, dest, width, crf, tmp)
        if not cut.data.get("program") or "video" not in edit.data["sources"][cut.src]:
            raise ValueError("全画幅转播必须绑定原视频")
        opts = {"video_track_timescale":"60000","movie_timescale":"60000"}
        with av.open(str(tmp),"w",options=opts) as movie:
            video = movie.add_stream("libx264",rate=60)
            video.width, video.height = width, width*9//16
            video.pix_fmt = "yuv420p"
            video.options = {"crf":str(crf),"preset":"fast" if width==1920 else "veryfast"}
            codec = video.codec_context
            codec.thread_count, codec.gop_size = 5, 120
            codec.color_range = codec.color_primaries = codec.color_trc = codec.colorspace = 1
            for frame in shots(edit,cut,render.state):
                if width != 1920:
                    frame = frame.reformat(width=width,height=width*9//16,threads=2)
                movie.mux(video.encode(frame))
            movie.mux(video.encode())
        if int(render.probe(tmp)["video"]["nb_frames"]) != cut.duration:
            raise ValueError("全画幅转播帧数异常")
        tmp.replace(dest)

    return output
