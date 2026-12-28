"""逐帧剪辑。可渲染指定镜头，分段缓存用于不中断地比较调色和速度曲线。"""
from __future__ import annotations

import argparse
from collections import OrderedDict
import hashlib
import json
import math
from pathlib import Path
import subprocess
import tempfile
import time

import av
import cv2 as cv
import numpy as np

if __package__:
    from . import look
    from .timeline import Edit, FPS, probe
else:
    import look
    from timeline import Edit, FPS, probe

cv.setNumThreads(3)


class Reader:
    """按显示时间戳寻址，解码相邻原始帧做快门采样，逐镜限制缓存量。"""

    def __init__(self, path, fps, width=1920, depth=False):
        self.container = av.open(str(path))
        self.stream = self.container.streams.video[0]
        self.width, self.height = width, width*9//16
        self.stream.codec_context.thread_count = 2 if depth else 3
        self.rate = fps
        self.converter = av.video.reformatter.VideoReformatter()
        self.depth = depth
        self.last = None
        self.buffer = OrderedDict()

    def close(self):
        self.container.close()
        self.buffer.clear()

    def get(self, idx):
        if idx in self.buffer:
            return self.buffer[idx]
        if self.last is None or self.last > idx or idx - self.last > self.rate * 2:
            pts = int(idx / self.rate / float(self.stream.time_base))
            self.container.seek(max(pts-2, 0), stream=self.stream, backward=True)
            self.it = self.container.decode(video=0)
            self.buffer.clear()
        for raw in self.it:
            f = round(float(raw.pts * raw.time_base)*self.rate)
            self.last = f
            if f < idx:
                continue
            if f != idx:
                raise RuntimeError(f"录制时间戳跳变 {idx} → {f}")
            img = self.converter.reformat(raw, width=self.width, height=self.height,
                                           format="gray" if self.depth else "bgr24",
                                           threads=1).to_ndarray()
            self.buffer[idx] = img
            if len(self.buffer)>6:
                self.buffer.popitem(last=False)
            return img
        raise EOFError(f"缺少第 {idx} 帧")

    def exposure(self, idx, span, bounds):
        # 采样窗不越过镜头边界。低速段按真实帧的时间距离分配权重。
        lo, hi = bounds
        idx = min(hi, max(lo, idx))
        if span == 0:
            # 重拍当帧锁定最近的真实采样，避免把两种开镜状态或两次明显位移叠在一起。
            return self.get(round(idx)).copy()
        if span <= 1.02:
            a = math.floor(idx)
            left = self.get(a)
            if idx-a < .07 or a>=hi:
                return left.copy()
            return cv.addWeighted(left, a+1-idx, self.get(a+1), idx-a, 0)
        a, b = max(lo, idx-span*.5), min(hi, idx+span*.5)
        frames = range(max(lo, round(a)), min(hi, round(b))+1)
        result, total = None, 0.
        for k in frames:
            weight = max(0, min(b, k+.5)-max(a, k-.5))
            if weight < .012:
                continue
            val = self.get(k)
            total += weight
            result = val.copy() if result is None else cv.addWeighted(
                result, 1.-weight/total, val, weight/total, 0.)
        return result if result is not None else self.get(round(idx)).copy()


def state(c, i):
    x = c.data
    pos = i/max(1, c.duration-1)
    zoom = look.param(x.get("zoom", 1.), pos)
    angle = look.param(x.get("roll", 0.), pos)
    ev = 0.
    at = i+c.start
    for frame, amp in x.get("accent", []):
        d = at-frame
        if -5<=d<=18:
            p = math.exp(-.5*(d/1.6)**2) if d<=0 else math.exp(-d/5.3)
            ev += amp*p
            zoom += amp*.046*p
    side, t = "cut", 0.
    for k, distance in (("enter", i), ("exit", c.duration-1-i)):
        mode = x.get(k, "cut")
        length = x.get(k+"_len", 9 if mode not in ("fade", "white") else 18)
        if distance>=length or mode=="cut":
            continue
        amount = ((length-distance)/length)**2
        if mode in ("push", "pull", "spin"):
            zoom += .17*amount
            if mode == "spin":
                angle += (5 if k=="enter" else -5)*amount
        if mode in ("left", "right", "up", "down"):
            zoom += .12*amount
        if amount>t:
            side, t = mode, amount
    return pos, zoom, angle, ev, side, t


def film_frame(image, depth, cut, i, rows, titles, width):
    x = cut.data
    frame = cut.start+i
    at = frame / FPS
    u, zoom, angle, flash, effect, transition = state(cut, i)
    w, h = width, int(round(width*848/1920/2))*2
    dy = look.param(x.get("y", 0.), u)
    dx = look.param(x.get("x", 0.), u)
    if effect in ("left", "right", "up", "down"):
        shift = transition*.049 * (-1 if i<cut.duration/2 else 1)
        if effect in ("left","right"):
            dx += shift*(1 if effect=="right" else -1)
        else:
            dy += shift*(1 if effect=="down" else -1)
    image = look.crop(image, zoom, angle, dx, dy, (w, h))
    if depth is not None:
        z = look.crop(depth, zoom, angle, dx, dy, (w, h))
        focus = look.param(x.get("focus", 125), u)
        image = look.lens(image, z, focus, look.param(x.get("lens", .85), u))
    if x.get("mirror"):
        half = image[:, :w//2] if x["mirror"] == "left" else image[:, w//2:]
        half2 = cv.flip(half, 1)
        image = np.hstack((half,half2) if x["mirror"] == "left" else (half2,half))
    image = look.grade(image, x.get("grade", "base"), x.get("ev", 0.),
                       x.get("vignette", .29), x.get("bloom", .18)+flash*.73)
    if x.get("backlight"):
        image = look.backlight(image, z if depth is not None else None, *x["backlight"])
    if flash > .001:
        image = cv.convertScaleAbs(image, alpha=1.+flash*.11, beta=flash*4)
    if x.get("soft"):
        image = look.scaled_blur(image, look.param(x["soft"], u)*w/1920)
    if x.get("view", cut.src.endswith("_pov")):
        is_scope = any(a<=cut.ticks[i]<b for a,b in x.get("scope", []))
        if is_scope:
            # 无 HUD 的原录自带变焦，镜圈只在 Demo 的实际开镜区间出现。
            image = look.reticle(image, True)
        elif x.get("cross", True):
            image = look.reticle(image, False)
    if effect not in ("cut", "fade", "white"):
        image = look.streak(image, effect, transition)
    if x.get("view", cut.src.endswith("_pov")) and x.get("feed", True):
        active = [r for r in rows if 0<=frame-r["frame"]<260]
        image = look.feed(image, active, frame)
    for title in titles:
        image = look.title(image, title, at)
    if effect == "fade":
        image = cv.convertScaleAbs(image, alpha=1.-look.smooth(math.sqrt(transition)))
    elif effect == "white":
        image = cv.convertScaleAbs(image, alpha=1.-transition*.35, beta=235*transition)
    bars = (w*9//16-h)//2
    return cv.copyMakeBorder(image, bars, bars, 0, 0, cv.BORDER_CONSTANT, value=(0,0,0))


def match_frame(frame, layer, tick, amount, progress, width, params):
    """以同一回放时刻的双机位画面做光轴叠化，出入镜头不中断场景运动。"""
    r, src = layer
    idx = src.seconds(tick)*src.fps
    over = r.exposure(idx, .95, (0, src.count-1))
    h = int(round(width*848/1920/2))*2
    k = math.sin(math.pi*progress)
    over = look.crop(over, 1.+.15*progress, 0., 0., 0., (width, h))
    over = look.grade(over, params.get("match_grade", params.get("grade", "base")),
                      params.get("match_ev", 0.), .29, .2)
    if any(a <= tick < b for a,b in params.get("match_scope", [])):
        over = look.reticle(over, True)
    pad = (frame.shape[0]-h)//2
    tile = frame[pad:pad+h]
    over = look.streak(over, "push", k*.78)
    other = look.streak(tile, "pull", k*.95)
    tile[:] = cv.addWeighted(over, amount, other, 1-amount, 3*k)
    return frame


def footage(edit, cut, width, selected=None):
    source = edit.sources[cut.src]
    v = Reader(source.movie, source.fps, width)
    depth = None
    if source.depth and cut.data.get("lens", 1):
        depth = Reader(source.depth, source.fps, width, True)
    blend = cut.data.get("match", [0,0])
    overlay = None
    if any(blend):
        ref = edit.sources[cut.data["sound"]]
        overlay = (Reader(ref.movie, ref.fps, width), ref)
    group = cut.data.get("group", cut.src.rsplit("_", 1)[0])
    rows = [e for e in edit.events if e["group"]==group]
    titles = edit.data.get("titles", [])
    impacts = {e["frame"] for e in rows if e["src"] == cut.src}
    # 回放的视野在开镜边界瞬间改变，前后两帧不能线性混合。
    for a, b in cut.data.get("scope", []):
        edges = (abs(cut.ticks - a) < 1.1) | (abs(cut.ticks - b) < 1.1)
        impacts.update(cut.frames[edges])
    ids = source.seconds(cut.ticks)*source.fps
    left, right = max(0, int(ids[0])), min(source.count-1, math.ceil(ids[-1]))
    try:
        for i, idx in enumerate(ids):
            if selected is not None and (cut.start+i) not in selected:
                continue
            blur = cut.data.get("shutter", .52) * source.fps/FPS
            span = min(10., max(.35, cut.speed[i]*blur))
            if cut.start+i in impacts or blur == 0:
                span = 0.
            frame = v.exposure(idx, span, (left, right))
            mat = depth.get(round(idx)) if depth else None
            out = film_frame(frame, mat, cut, i, rows, titles, width)
            if overlay:
                u = min((i+1)/(blend[0]+1), (cut.duration-i)/(blend[1]+1), 1.)
                if u < 1:
                    out = match_frame(out, overlay, cut.ticks[i], 1-look.smooth(u), u, width, cut.data)
            yield cut.start+i, out
    finally:
        v.close()
        if depth:
            depth.close()
        if overlay:
            overlay[0].close()


def encoder(width, path, crf):
    return [
        "ffmpeg", "-v", "error", "-xerror", "-nostdin", "-y", "-f", "rawvideo",
        "-pixel_format", "bgr24", "-video_size", f"{width}x{width*9//16}", "-r", str(FPS),
        "-i", "-", "-an", "-filter_threads", "2", "-vf",
        "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,"
        "setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709",
        "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
        "-c:v", "libx264", "-threads", "5", "-preset", "fast" if width==1920 else "veryfast",
        "-crf", str(crf), "-g", "120",
        "-video_track_timescale", "60000", "-movie_timescale", "60000", str(path)]


def render_one(edit, c, dest, width, crf):
    # 相同片段可能同时服务于预览和终版，临时文件各自独立。
    with tempfile.TemporaryDirectory(prefix=".shot-", dir=dest.parent) as scratch:
        _encode_one(edit, c, dest, width, crf, Path(scratch)/"frame.mp4")


def _encode_one(edit, c, dest, width, crf, tmp):
    with subprocess.Popen(encoder(width, tmp, crf), stdin=subprocess.PIPE) as proc:
        try:
            for _, frame in footage(edit, c, width):
                proc.stdin.write(memoryview(np.ascontiguousarray(frame)))
        finally:
            proc.stdin.close()
        if proc.wait() != 0:
            raise RuntimeError(f"编码失败 {dest}")
    if int(probe(tmp)["video"]["nb_frames"]) != c.duration:
        raise RuntimeError(f"镜头帧数不符 {dest}")
    tmp.replace(dest)


def render(edit, work, width, crf, only=None):
    work.mkdir(exist_ok=True, parents=True)
    stamp = hashlib.sha256()
    for name in ["render.py", "look.py", "timeline.py"]:
        stamp.update(Path(__file__).with_name(name).read_bytes())
    files = []
    for k,c in enumerate(edit.cuts,1):
        opt = edit.data["sources"][c.src]
        src = edit.sources[c.src]
        rows = [e for e in edit.events if c.start-260<e["frame"]<c.stop]
        titles = [t for t in edit.data.get("titles", []) if t["at"] < c.stop/FPS
                  and t["at"]+t["dur"] > c.start/FPS]
        version = stamp.copy()
        picture = {key: val for key,val in c.data.items() if key not in ("db","edge","mute")}
        version.update(json.dumps([opt,picture,width,crf,rows,titles], sort_keys=True).encode())
        inputs = [src.movie, src.depth]
        if any(c.data.get("match", [])):
            other = edit.sources[c.data["sound"]]
            version.update(str((other.offset, other.meta["start_tick"])).encode())
            inputs.append(other.movie)
        version.update(str((src.offset, src.meta["start_tick"])).encode())
        for f in inputs:
            if f:
                version.update(str((f,f.stat().st_size,f.stat().st_mtime_ns)).encode())
        dest = work / (version.hexdigest()[:22]+".mp4")
        files.append(dest)
        if (only and k not in only) or dest.exists():
            continue
        start = time.monotonic()
        render_one(edit,c,dest,width,crf)
        print(k, c.src, c.duration, "帧", round(time.monotonic()-start,1), "秒", flush=True)
    return files


def chapters(data):
    """以帧为单位写入可选的播放器章节，不会在画面中叠字。"""
    def clean(s):
        s = " ".join(str(s).split())
        for char in ("\\", "=", ";", "#"):
            s = s.replace(char, "\\"+char)
        return s
    items = data.get("chapters", [])
    lines = [";FFMETADATA1"]
    for k in ("title", "comment"):
        if data.get(k):
            lines.append(k+"="+clean(data[k]))
    for i, row in enumerate(items):
        a = row["frame"]
        b = data["frames"] if i == len(items)-1 else items[i+1]["frame"]
        name = clean(row["title"])
        if (not name or not isinstance(a,int) or not 0 <= a < b <= data["frames"]
                or (i == 0 and a != 0)):
            raise ValueError(f"章节时间或标题不合法 {i+1}")
        lines.extend(["[CHAPTER]", f"TIMEBASE=1/{FPS}", f"START={a}", f"END={b}", f"title={name}"])
    return "\n".join(lines)+"\n"


def mux(files, mix, out, data=None):
    if out.exists():
        raise FileExistsError(out)
    out.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(prefix=".edit-", dir=out.parent) as scratch:
        assemble(files, mix, out, data, Path(scratch))


def assemble(files, mix, out, data, scratch):
    cfg = scratch/"input.txt"
    meta = scratch/"chapters.txt"
    def entry(f):
        return "file '" + f.resolve().as_posix().replace("'", "'\\''") + "'"
    cfg.write_text("\n".join(entry(f) for f in files)+"\n", encoding="utf8")
    temp = scratch/"mux.mp4"
    cmd = ["ffmpeg","-v","error","-nostdin","-xerror","-y","-f","concat","-safe","0","-i",str(cfg)]
    if mix:
        cmd.extend(["-i", str(mix)])
    with_meta = data and (data.get("chapters") or data.get("title"))
    if with_meta:
        meta.write_text(chapters(data), encoding="utf8")
        cmd.extend(["-f", "ffmetadata", "-i", str(meta)])
    cmd.extend(["-map", "0:v:0"])
    if mix:
        cmd.extend(["-map", "1:a:0", "-c:a", "aac", "-b:a", "320k"])
    if with_meta:
        number = "2" if mix else "1"
        cmd.extend(["-map_metadata", number, "-map_chapters", number])
    cmd.extend(["-c:v", "copy", "-movflags", "+faststart", "-video_track_timescale", "60000",
                "-movie_timescale", "60000", str(temp)])
    subprocess.run(cmd, check=True)
    if out.exists():
        raise FileExistsError(out)
    temp.rename(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("script", type=Path)
    ap.add_argument("work", type=Path)
    ap.add_argument("--width", type=int, default=1920, choices=[640, 960, 1280, 1920])
    ap.add_argument("--crf", type=int, default=14)
    ap.add_argument("--only", type=int, nargs="+")
    ap.add_argument("--stills", type=int, nargs="+")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--audio", type=Path)
    args = ap.parse_args()
    edit = Edit(args.script)
    if args.stills:
        frames = set(args.stills)
        args.work.mkdir(exist_ok=True, parents=True)
        for c in edit.cuts:
            if any(c.start<=i<c.stop for i in frames):
                for k,image in footage(edit, c, args.width, frames):
                    cv.imwrite(str(args.work/f"{k:05}.jpg"), image, [cv.IMWRITE_JPEG_QUALITY, 96])
        return
    files = render(edit, args.work, args.width, args.crf, args.only)
    if args.out:
        mux(files, args.audio, args.out, edit.data)
        check = probe(args.out)
        if int(check["video"]["nb_frames"]) != edit.frames:
            raise RuntimeError("合并后帧数与剪辑表不符")


if __name__=="__main__":
    main()
