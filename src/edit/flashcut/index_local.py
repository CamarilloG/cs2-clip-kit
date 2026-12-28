"""本机两批原录的入库适配示例。不会读取旧片剪辑表和成片。"""
import argparse
from collections import defaultdict
from pathlib import Path
from catalog import read,register,write


def index(archive, legacy, songs):
    takes=archive/"takes"
    scenes={(v["hash"],str(v["sid"]),v["round"]):v for p in ("scenes.json","pros.json")
            for v in read(archive/p)}
    calibration=read(archive/"calibration.json")
    cams=defaultdict(list)
    primary=[]
    for file in sorted(takes.glob("*/record_meta.json")):
        plan=read(file)["plan"]
        if plan.get("cameras"):
            cams[plan["demo_sha256"]].append(file.parent.name)
        elif plan.get("kills"):
            primary.append((file.parent.name,plan))
    clips={}
    for key,p in primary:
        match=p["demo_sha256"]
        scene=scenes.get((match,str(p["player_steamid"]),p["round"]))
        if not scene:
            continue
        side=int(scene["kills"][0]["attacker_team_num"])
        clips[key]=register(takes,key,match,scene["sid"],scene["round"],scene["map"],
                            [e["tick"] for e in scene["kills"]],side,cams[match],calibration[key]["offset"])
    if legacy:
        for file in sorted(legacy.glob("m[0-9].json")):
            match=read(file)
            for r in match["candidates"]:
                key=file.stem+"r"+str(r["round"]).zfill(2)
                if (legacy/"recordings"/key/"record_meta.json").is_file():
                    clips[key]=register(legacy/"recordings",key,match["sha256"],match["sid"],r["round"],
                        match["map"],[x["tick"] for x in r["kills"]],{"T":2,"CT":3}[r["side"]])
    tracks={
        "phantom":dict(name="Justice · Phantom Pt. II (Soulwax Remix)",bpm=127,
            file=str(songs/"justice_phantom2_soulwax_hq.flac"),cue=319.43088976377953+32*60/127,
            sha256="be9f7fda646fdecfdf39b1358ec4b3cfce3d9f859172f0e5dd8118534ca15cc9",available=48),
        "spell":dict(name="Feed Me · The Spell",bpm=128,file=str(songs/"feedme_the_spell_hq.flac"),
            cue=187.50,sha256="4aa033bfcf3ac2a8c37d51ed4b5f8e20dc2bf94d78651f6de5b8d55b04f478c1",available=36)}
    return dict(tracks=tracks,clips=clips)


if __name__=="__main__":
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("archive",type=Path)
    ap.add_argument("songs",type=Path)
    ap.add_argument("output",type=Path)
    ap.add_argument("--legacy",type=Path)
    a=ap.parse_args()
    book=index(a.archive.resolve(),a.legacy,a.songs.resolve())
    write(a.output,book)
    print("已登记",len(book["clips"]),"个回合")
