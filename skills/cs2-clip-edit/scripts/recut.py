"""拆出可编辑的一章或若干完整镜头，保留输出帧、原始 tick 和原速音乐的对应关系。"""
from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys

FPS = 60
SR = 48_000


def bounds(doc, chapter, shots):
    cuts = doc["cuts"]
    edges = [c["keys"][0][0] for c in cuts] + [doc["frames"]]
    if (not cuts or edges[0] or any(type(v) is not int for v in edges)
            or any(a >= b for a, b in zip(edges, edges[1:]))
            or any(c["keys"][-1][0] != edges[j+1] for j, c in enumerate(cuts))):
        raise ValueError("镜头表不连续")
    if chapter is not None:
        chapters = [c["frame"] for c in doc.get("chapters", [])] + [doc["frames"]]
        if not 1 <= chapter < len(chapters) or shots:
            raise ValueError("章节编号无效")
        if chapters[0] or any(a >= b for a, b in zip(chapters, chapters[1:])):
            raise ValueError("章节顺序不正确")
        lo, hi = chapters[chapter-1:chapter+1]
        if lo not in edges or hi not in edges:
            raise ValueError("章节边界位于镜头内部。可改选完整镜头，或从成片逐帧导出")
        return edges.index(lo), edges.index(hi), lo, hi
    first, last = shots or (1, len(cuts))
    if not 1 <= first <= last <= len(cuts):
        raise ValueError("镜头范围为首尾均含的原编号，从 1 开始")
    return first-1, last, edges[first-1], edges[last]


def view_change(c, new, original):
    old = c["src"]
    src = original["sources"]
    if new not in src or not src[old].get("sha256") or src[old]["sha256"] != src[new].get("sha256"):
        raise ValueError("换机位需要同一个已知 Demo 的 SHA-256")
    if new == old:
        raise ValueError("替换机位与原机位相同")
    c["src"] = new
    c.setdefault("group", old.rsplit("_", 1)[0])
    c.setdefault("sound", old)
    if c["sound"] == new:
        del c["sound"]
    for k in ("lens", "focus", "backlight", "mirror", "match", "match_grade", "match_ev",
              "view", "cross", "zoom", "x", "y", "roll", "scope", "soft", "vignette"):
        c.pop(k, None)
    if new.endswith("_pov"):
        scope = [pair for row in original["cuts"] if row["src"] == new
                 for pair in row.get("scope", [])]
        if scope:
            c["scope"] = [list(t) for t in sorted(set(map(tuple, scope)))]


def verify_actor(doc, index, new, plan):
    """第一视角须与该章主角相符，离线精简记录可以回查原片同一机位。"""
    if not new.endswith("_pov") and not plan.get("pov_names") and not plan.get("player_name"):
        return
    cut = doc["cuts"][index-1]
    at = cut["keys"][0][0]
    edges = [x["frame"] for x in doc.get("chapters", [])] or [0]
    lo, hi = next((a, b) for a, b in zip(edges, edges[1:]+[doc["frames"]]) if a <= at < b)
    sha = doc["sources"][new]["sha256"]
    def actor(e):
        return (e.get("player") or "").strip().casefold()

    def same(e):
        return doc["sources"][e["src"]].get("sha256") == sha

    chapter = [e for e in doc["events"] if lo <= e["frame"] < hi and same(e)]
    exact = [e for e in chapter if at <= e["frame"] < cut["keys"][-1][0]]
    wanted = {actor(e) for e in exact or chapter if actor(e)}
    names = plan.get("pov_names") or [plan.get("player_name") or ""]
    planned = {n.strip().casefold() for n in names if n.strip()}
    prior = {actor(e) for e in doc["events"] if e["src"] == new and actor(e)}
    actual = planned or prior
    if len(wanted) != 1 or wanted != actual or prior and prior != wanted:
        raise ValueError(f"第 {index} 镜的第一视角主角不符或无法确认，请核对原录身份")
    return "原录" if planned else "原片同机位事件"


def split(doc, *, chapter=None, shots=None, swaps=None, grades=None, plain_edges=False):
    i, j, lo, hi = bounds(doc, chapter, shots)
    swaps, grades = swaps or {}, grades or {}
    if any(not i < num <= j for num in set(swaps) | set(grades)):
        raise ValueError("修改对象必须属于导出的原始镜头范围")
    out = {"frames": hi-lo, "sources": {}, "music": [], "cuts": [], "events": [], "titles": [],
           "chapters": [], "title": doc.get("title", "高光"), "trim_db": doc.get("trim_db", 0.)}
    used = set()
    for index in range(i, j):
        c = deepcopy(doc["cuts"][index])
        a, b = c["keys"][0][0], c["keys"][-1][0]
        if index+1 in swaps:
            view_change(c, swaps[index+1], doc)
        if index+1 in grades:
            c["grade"] = grades[index+1]
            if any(c.get("match", [])):
                c["match_grade"] = c["grade"]
        for key in c["keys"] + c.get("accent", []):
            key[0] -= lo
        for e in doc["events"]:
            if a <= e["frame"] < b:
                out["events"].append(dict(e, src=c["src"], frame=e["frame"]-lo,
                                          time=e["time"]-lo/FPS))
        used.update([c["src"], c.get("sound", c["src"])])
        out["cuts"].append(c)
    if plain_edges:
        for c, field in [(out["cuts"][0], "enter"), (out["cuts"][-1], "exit")]:
            c.pop(field, None)
            c.pop(field+"_len", None)
    out["sources"] = {key: deepcopy(doc["sources"][key]) for key in sorted(used)}
    for title in doc.get("titles", []):
        if title["at"] < hi/FPS and title["at"]+title["dur"] > lo/FPS:
            out["titles"].append(dict(title, at=title["at"]-lo/FPS))
    for row in doc.get("chapters", []):
        if lo <= row["frame"] < hi:
            out["chapters"].append(dict(row, frame=row["frame"]-lo))
    if not out["chapters"] or out["chapters"][0]["frame"]:
        out["chapters"].insert(0, {"frame": 0, "title": f"镜头 {i+1}–{j}"})
    if len(out["chapters"]) == 1:
        out["title"] = out["chapters"][0]["title"]
    return out, dict(source_start=lo, source_stop=hi,
                     shot_numbers=list(range(i+1, j+1)), frames=hi-lo)


def pairs(values, valid=None):
    out = {}
    for spec in values or []:
        number, sep, name = spec.partition("=")
        if not sep or not number.isdigit() or not name or int(number) in out:
            raise ValueError("使用不重复的 镜头编号=值")
        if valid and name not in valid:
            raise ValueError("未知调色预设")
        out[int(number)] = name
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("edit", type=Path)
    p.add_argument("output", type=Path, help="新建子工程目录")
    p.add_argument("--engine", type=Path, required=True, help="可信的 echoes 引擎目录")
    sel = p.add_mutually_exclusive_group()
    sel.add_argument("--chapter", type=int)
    sel.add_argument("--shots", nargs=2, type=int, metavar=("FIRST", "LAST"))
    p.add_argument("--swap", action="append", help="原镜头序号=已校准的同场机位编号")
    p.add_argument("--grade", action="append", help="原镜头序号=调色预设")
    p.add_argument("--plain-edges", action="store_true", help="去掉片段外沿原本用于上下章衔接的转场")
    p.add_argument("--plan", action="store_true", help="只列影响范围，不读取原录或写入文件")
    args = p.parse_args()
    doc = json.loads(args.edit.read_bytes())
    out, change = split(doc, chapter=args.chapter, shots=args.shots, swaps=pairs(args.swap),
                        grades=pairs(args.grade, {"base", "steel", "night", "shade", "sun"}),
                        plain_edges=args.plain_edges)
    base = args.edit.resolve().parent
    out["takes"] = str((base/doc["takes"]).resolve())
    change.update(events=len(out["events"]), sources=sorted(out["sources"]),
                  swaps=args.swap or [], grades=args.grade or [], plain_edges=args.plain_edges)
    if args.plan:
        print(json.dumps(change, ensure_ascii=False))
        return
    if args.output.exists():
        raise FileExistsError(args.output)
    for mod in ("timeline", "sound"):
        (args.engine/(mod+".py")).resolve(strict=True)
    sys.path.insert(0, str(args.engine.resolve()))
    from timeline import Edit, Source
    from sound import score
    from scipy.io import wavfile
    Edit(args.edit, sources=False)
    for number, name in pairs(args.swap).items():
        plan = Source.load(Path(out["takes"])/name, out["sources"][name]).meta
        proof = verify_actor(doc, number, name, plan)
        if proof:
            change.setdefault("pov_identity", {})[str(number)] = proof
    # 切出已经按原时间线叠好淡化的配乐，避免从交叉淡化中间重启一条歌。
    if doc.get("music"):
        score_all = score(doc, base)
        pcm = score_all[change["source_start"]*(SR//FPS):change["source_stop"]*(SR//FPS)]
        if len(pcm) != out["frames"]*(SR//FPS):
            raise ValueError("配乐长度不符")
    args.output.mkdir(parents=True, exist_ok=False)
    if doc.get("music"):
        music = args.output/"music.wav"
        wavfile.write(music, SR, pcm)
        with music.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        out["music"] = [dict(file=music.name, sha256=digest, at=0., start=0.,
                             length=out["frames"]/FPS, db=0., fade=[0., 0.])]
    candidate = args.output/"draft.json"
    with candidate.open("x", encoding="utf8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    checked = Edit(candidate)
    checked.log(args.output)
    candidate.rename(args.output/"edit.json")
    with (args.output/"mapping.json").open("x", encoding="utf8") as f:
        json.dump(change, f, ensure_ascii=False, indent=2)
    print(json.dumps(change, ensure_ascii=False))


if __name__ == "__main__":
    main()
