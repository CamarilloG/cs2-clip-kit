"""带原生界面或界面状态未知的录制。保留画幅，沿用同一时间曲线与实录混音。"""
from __future__ import annotations

from fractions import Fraction
import math
from pathlib import Path
import subprocess


def load_native(name, movie, audio, meta, offset):
    from echoes.timeline import Source,probe
    info=probe(movie)
    v=info["video"]
    a=(info if movie==audio else probe(audio))["audio"]
    rate=float(Fraction(v["avg_frame_rate"]))
    count=int(v["nb_frames"])
    if (v["width"]*9 != v["height"]*16 or not 24<=rate<=240 or
            abs(float(v["start_time"]))>.001 or abs(float(a.get("start_time",0)))>.02 or
            abs(float(a["duration"])-count/rate)>.12 or int(a["channels"])!=2):
        raise ValueError("需要时间对齐的 16:9 定帧率画面和双声道比赛声")
    if meta.get("tickrate")!=64:
        raise ValueError("仅支持 64 tick 时间线")
    if offset is None:
        offset=count/rate-(meta["end_tick"]-meta["start_tick"])/64
    if not math.isfinite(offset) or abs(offset)>.5:
        raise ValueError("原录时间需要重新校准")
    return Source(name,movie,None,audio,rate,count,meta,offset)


def native_source(clip):
    return load_native(clip["pov"],Path(clip["movie"]),Path(clip["audio"]),
                       clip["clock"],clip["offset"])


def render_full(edit, clip, folder, movie, width):
    import cv2 as cv
    import numpy as np
    from echoes import look,render,sound,verify
    from echoes.timeline import probe
    src=native_source(clip)
    edit.sources={src.name:src}
    for c in edit.cuts:
        c.check(src)
    edit.log(folder)
    sound.mix(edit,folder)
    track=folder/"mix.wav"
    picture=folder/"picture.mp4"
    raw=render.Reader(src.movie,src.fps,width)
    anchors={e["frame"] for e in edit.events}
    try:
        with subprocess.Popen(render.encoder(width,picture,16),stdin=subprocess.PIPE) as enc:
            try:
                for cut in edit.cuts:
                    print("原画幅镜头",cut.start,cut.stop,flush=True)
                    for i,tick in enumerate(cut.ticks):
                        frame=cut.start+i
                        idx=src.seconds(tick)*src.fps
                        span=0 if frame in anchors else min(3.,cut.speed[i]*src.fps/120)
                        img=raw.exposure(idx,span,(0,src.count-1))
                        _,_,_,flash,effect,amount=render.state(cut,i)
                        img=look.grade(img,cut.data["grade"],0.,.14,.08+.35*flash)
                        if effect=="fade":
                            img=cv.convertScaleAbs(img,alpha=1.-look.smooth(math.sqrt(amount)))
                        elif effect!="cut":
                            img=look.streak(img,effect,amount*.56)
                        for title in edit.data["titles"]:
                            img=look.title(img,title,frame/60)
                        enc.stdin.write(memoryview(np.ascontiguousarray(img)))
            finally:
                enc.stdin.close()
        if enc.returncode:
            raise RuntimeError("原画幅编码失败")
    finally:
        raw.close()
    render.mux([picture],track,movie,edit.data)
    streams=probe(movie)
    v,a=streams["video"],streams["audio"]
    decoded=verify.video_stats(movie,edit)
    audio=verify.audio_stats(movie)
    sync=verify.compare_audio(track,movie,edit.frames/60)
    chapters=verify.chapter_stats(movie,edit)
    # 该路线全画幅，不对顶部和底部要求纯黑。
    passed=(v["codec_name"]=="h264" and Fraction(v["avg_frame_rate"])==60
            and int(v["nb_frames"])==edit.frames and decoded["width"]==width
            and decoded["max_pts_error_ms"]<.1 and chapters["max_time_error_ms"]<=1
            and all(v.get(key)=="bt709" for key in ("color_space","color_transfer","color_primaries"))
            and a["codec_name"]=="aac" and int(a["sample_rate"])==48000 and int(a["channels"])==2
            and abs(float(a["duration"])-edit.frames/60)<=1/60
            and abs(float(a["start_time"])-float(v["start_time"]))<=.001
            and audio["dbtp"]<-.1 and sync["max_delay_samples"]<=2 and sync["min_corr"]>=.95)
    return dict(video=decoded,audio=audio,mux=sync,chapters=chapters,passed=bool(passed))


def ingest(row):
    """平台交接单段原录。起始 tick 对应视频第 0 帧，事件由回放服务给出。"""
    if __package__:
        from .catalog import valid_id
    else:
        from catalog import valid_id
    path=Path(row["movie"]).resolve(strict=True)
    if path.suffix.lower()!=".mp4" or not str(row.get("actor","")).isdigit() or not int(row["actor"]):
        raise ValueError("需要登记过主角的 MP4 原录")
    clock=dict(start_tick=row["start_tick"],tickrate=row["tickrate"])
    src=load_native(valid_id(row["pov"]),path,path,clock,row.get("offset",0.))
    return dict(root=str(path.parent),pov=src.name,player=row["player"],round=row["round"],
                map=row["map"],side=row["side"],sha256=row["sha256"],offset=src.offset,
                lo=math.ceil(clock["start_tick"]-src.offset*64)+1,
                hi=math.floor(clock["start_tick"]+((src.count-1)/src.fps-src.offset)*64)-1,
                events=row["events"],cameras={},skipped=[],movie=str(path),audio=str(path),clock=clock)
