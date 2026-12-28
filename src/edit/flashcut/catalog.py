"""接收录制服务的可信元数据。素材标识、阵营、歌曲与目录均由服务端配置。"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import re


def read(path):
    return json.loads(Path(path).read_bytes())


def write(path, data):
    with Path(path).open("x", encoding="utf8") as out:
        json.dump(data, out, ensure_ascii=False, indent=2, allow_nan=False)


def sha(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()


def valid_id(name):
    if not isinstance(name,str) or not re.fullmatch("[a-zA-Z0-9_-]{1,72}",name):
        raise ValueError("素材标识无效")
    return name


def get_source(root, name, match, offset=None):
    from echoes.timeline import Source
    folder = (root/valid_id(name)).resolve(strict=True)
    if folder.parent != root:
        raise ValueError("原录必须位于登记的素材目录")
    opt = {"sha256":match}
    if offset is not None:
        opt["offset"] = offset
    meta=read(folder/"record_meta.json")
    if not meta.get("clean_hud") and not meta["plan"].get("cameras"):
        if __package__:
            from .native import load_native
        else:
            from native import load_native
        if meta["plan"]["demo_sha256"] != match:
            raise ValueError("原录比赛不匹配")
        take=folder/Path(meta["streams"]["take_dir"].replace(chr(92),"/")).name
        source=load_native(name,take/"beauty/video.mp4",take/"audio.wav",meta["plan"],offset)
    else:
        source = Source.load(folder, opt)
    lo = math.ceil(source.meta["start_tick"]-source.offset*64)+1
    hi = math.floor(source.meta["start_tick"]+((source.count-1)/source.fps-source.offset)*64)-1
    return source,max(lo,source.meta["start_tick"]),min(hi,source.meta["end_tick"])


def material(row, allow_angles=True):
    if "movie" in row:
        if sha(row["movie"]) != row["movie_sha256"]:
            raise ValueError("录制 MP4 与登记版本不一致")
        if __package__:
            from .native import ingest
        else:
            from native import ingest
        return ingest(row)
    root = Path(row["root"]).resolve(strict=True)
    match = row["sha256"]
    if not re.fullmatch("[a-f0-9]{64}",match):
        raise ValueError("缺少比赛指纹")
    pov,lo,hi = get_source(root,row["pov"],match,row.get("offset"))
    meta = pov.meta
    if (str(meta["player_steamid"]) != str(row["actor"]) or not int(row["actor"])
            or meta["round"] != row["round"] or meta["map_name"] != row["map"]
            or meta.get("cameras") or len(meta.get("shots",[])) > 1):
        raise ValueError("原录身份、回合或拍摄方式与请求不一致")
    if [k["tick"] for k in meta["kills"]] != row["ticks"]:
        raise ValueError("回合事件与录制清单不一致")
    events=[]
    for k in meta["kills"]:
        if k["round"] != row["round"]:
            raise ValueError("混入其他回合事件")
        target=str(k.get("victim_steamid") or "")
        key=target if target not in ("","0") else str(k["seq"])+"-"+k["victim"]
        events.append(dict(id=str(k["tick"])+"-"+key,tick=k["tick"],other=k["victim"].strip(),
                           hs=bool(k["headshot"]),pos=k.get("victim_pos")))
    cameras,skipped={},[]
    full=not read(root/pov.name/"record_meta.json").get("clean_hud")
    if allow_angles and not full:
        for name in row.get("cameras",[]):
            try:
                src,a,b = get_source(root,name,match)
                data=src.meta
                checks=data.get("sight_check",[])
                if data["map_name"]!=meta["map_name"] or len(checks)!=len(data["cameras"]):
                    raise ValueError("缺少同场预检证据")
                shots=[points for points,check in zip(data["cameras"],checks)
                       if check.get("blocked")==[] and len(points)>=2
                       and all(len(p)==9 and all(math.isfinite(x) for x in p) and 10<p[7]<150 for p in points)
                       and all(x[0]<y[0] for x,y in zip(points,points[1:]))]
                if not shots:
                    raise ValueError("无可用机位")
                cameras[name]=dict(shots=shots,sha256=match,lo=a,hi=b,offset=src.offset,depth=bool(src.depth))
            except Exception as exc:
                skipped.append([name,type(exc).__name__])
    return dict(pov=pov.name,root=str(root),offset=pov.offset,sha256=match,lo=lo,hi=hi,
                map=row["map"],round=row["round"],side=row["side"],player=meta["player_name"].strip(),
                events=events,cameras=cameras,skipped=skipped,
                **(dict(movie=str(pov.movie),audio=str(pov.audio),clock=dict(start_tick=meta["start_tick"],
                     tickrate=meta["tickrate"])) if full else {}))


def register(takes, key, match, actor, number, map_name, ticks, side, cameras=(), offset=None):
    row=dict(pov=valid_id(key),root=str(Path(takes).resolve(strict=True)),
             sha256=match,actor=str(actor),round=number,map=map_name,ticks=ticks,side=side,
             cameras=list(cameras))
    if offset is not None:
        row["offset"]=float(offset)
    return row
