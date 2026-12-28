"""CS2 高光快剪单任务入口。只接收已登记的片段和模板标识，全程本机离线执行。"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
import tempfile
from time import monotonic

HERE=Path(__file__).resolve().parent
if __package__:
    from . import catalog,planner,native
else:
    sys.path.insert(0,str(HERE))
    import catalog,planner,native


def digest(obj):
    return hashlib.sha256(json.dumps(obj,sort_keys=True,allow_nan=False,
                                    ensure_ascii=False,separators=(",",":")).encode()).hexdigest()


def request(job,book,profiles):
    if not isinstance(job,dict) or set(job)!={"clip_id","style"}:
        raise ValueError("任务只接受 clip_id 与 style")
    key=catalog.valid_id(job["clip_id"])
    style=catalog.valid_id(job["style"])
    if key not in book["clips"] or style not in profiles:
        raise ValueError("回合或模板未登记")
    preset=profiles[style]
    return book["clips"][key],preset,book["tracks"][preset["track"]]


def source_version(clip,doc):
    files=set()
    if "movie" in clip:
        files.update([Path(clip["movie"]),Path(clip["audio"])])
    else:
        for name in doc["sources"]:
            folder=Path(clip["root"])/name
            meta=folder/"record_meta.json"
            take=folder/Path(catalog.read(meta)["streams"]["take_dir"].replace(chr(92),"/")).name
            files.update([meta,take/"beauty/video.mp4",take/"audio.wav"])
            if (take/"depth/video.mp4").exists():
                files.add(take/"depth/video.mp4")
    return [(str(p),p.stat().st_size,p.stat().st_mtime_ns) for p in sorted(files)]


def prepare(job,book,width,profiles=None,disable_angles=False):
    from echoes import timeline
    if width not in (640,960,1280,1920):
        raise ValueError("不支持的输出尺寸")
    profiles=profiles or catalog.read(HERE/"styles.json")
    row,style,track=request(job,book,profiles)
    if catalog.sha(track["file"]) != track["sha256"]:
        raise ValueError("原曲文件与已校准的版本不一致")
    clip=catalog.material(row,style["angles"] and not disable_angles)
    doc,info=planner.arrange(clip,style,track)
    if "movie" in clip:
        doc["format"]="full-frame"
        for cut in doc["cuts"]:
            cut.update(view=False,feed=False)
    runtime=Path(timeline.__file__).parent
    versions=[catalog.sha(f) for base,files in [(HERE,["planner","catalog","native","generate"]),
              (runtime,["render","sound","timeline","verify","build","look"])] for f in
              [base/(k+".py") for k in files]]
    raw=source_version(clip,doc)
    fingerprint=digest([job,width,doc,style,track,raw,versions,clip.get("clock")])
    info.update(job=job,style=style["label"],version=style["version"],song=track["name"],
                width=width,fingerprint=fingerprint,format=doc.get("format","cinemascope"),
                unavailable=clip["skipped"],camera_shots=sum(c["src"]!=clip["pov"] for c in doc["cuts"]),
                shots=len(doc["cuts"]),ticks=[e["tick"] for e in doc["events"]],
                event_frames=[e["frame"] for e in doc["events"]])
    return clip,doc,info,raw


def validate_time(doc,clip,script):
    from echoes.timeline import Edit
    ed=Edit(script,sources="movie" not in clip)
    if "movie" in clip:
        src=native.native_source(clip)
        for c in ed.cuts:
            c.check(src)
    if len(doc["events"])!=sum(map(len,planner.ordered(clip).values())):
        raise ValueError("缺少事件")
    for c in ed.cuts:
        if min(c.speed)<0 or max(c.speed)>3.2:
            raise ValueError("动作速度超出模板范围")
    return ed


def encode(clip,doc,proof,raw,folder):
    from echoes import build
    start=monotonic()
    script=folder/"edit.json"
    catalog.write(script,doc)
    ed=validate_time(doc,clip,script)
    movie=folder/"highlight.mp4"
    work=folder/"work"
    width=proof["width"]
    if "movie" in clip:
        work.mkdir()
        stats=native.render_full(ed,clip,work,movie,width)
    else:
        build.build(script,movie,work,width,16)
        stats=catalog.read(next(work.glob("highlight-*/verify.json")))
    if not stats["passed"] or stats["video"]["frames"]!=doc["frames"] or stats["video"]["width"]!=width:
        raise RuntimeError("未通过音画验收")
    if source_version(clip,doc)!=raw:
        raise RuntimeError("录制文件在处理过程中发生变化")
    catalog.write(folder/"quality.json",stats)
    proof.update(passed=True,sha256=catalog.sha(movie),render_seconds=round(monotonic()-start,3),
                 duration=doc["frames"]/60,mux_delay=stats["mux"]["max_delay_samples"])
    catalog.write(folder/"result.json",proof)


def run(job,book,out,width=1280,plan_only=False):
    """由受信任的调用端限定授权范围与输出根。播放器不提交本机路径、脚本或曲目文件。"""
    from filelock import FileLock
    out=Path(out).resolve()
    out.mkdir(exist_ok=True,parents=True)
    clip,doc,proof,raw=prepare(job,book,width)
    identity=proof["fingerprint"]
    dest=out/(job["clip_id"]+"-"+job["style"]+"-"+identity[:16])
    if plan_only:
        with tempfile.TemporaryDirectory(dir=out) as scratch:
            script=Path(scratch)/"edit.json"
            catalog.write(script,doc)
            validate_time(doc,clip,script)
        return dict(plan=proof,edit=doc)
    with FileLock(str(dest)+".lock",timeout=1800):
        if dest.exists():
            record=catalog.read(dest/"result.json")
            if (record.get("passed") and record["fingerprint"]==identity and
                    record["sha256"]==catalog.sha(dest/"highlight.mp4")):
                return dict(movie=str(dest/"highlight.mp4"),cache_hit=True,result=record)
            raise RuntimeError("已有结果与验收记录不符，保留原件")
        with tempfile.TemporaryDirectory(prefix=".generating-",dir=out) as scratch:
            folder=Path(scratch)/"job"
            folder.mkdir()
            try:
                encode(clip,doc,proof,raw,folder)
            except Exception as error:
                if not proof["camera_shots"]:
                    raise
                print("场外版未通过，使用同回合第一视角重试",type(error).__name__,flush=True)
                clip,doc,proof,raw=prepare(job,book,width,disable_angles=True)
                proof.update(fingerprint=identity,fallback=type(error).__name__)
                folder=Path(scratch)/"fallback"
                folder.mkdir()
                encode(clip,doc,proof,raw,folder)
            # 只在文件完整并验收通过后才对播放器可见。
            folder.rename(dest)
    return dict(movie=str(dest/"highlight.mp4"),cache_hit=False,result=proof)


if __name__=="__main__":
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--catalog",type=Path,default=HERE/"catalog.json")
    ap.add_argument("--output",type=Path,default=HERE.parent/"生成结果")
    ap.add_argument("--clip",required=True)
    ap.add_argument("--style",choices=["pulse","cinema"],default="pulse")
    ap.add_argument("--width",type=int,default=1280)
    ap.add_argument("--plan",action="store_true")
    a=ap.parse_args()
    answer=run(dict(clip_id=a.clip,style=a.style),catalog.read(a.catalog),a.output,a.width,a.plan)
    print(json.dumps(answer,ensure_ascii=False,allow_nan=False),flush=True)
