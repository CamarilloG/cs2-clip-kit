"""多首歌的长集锦：按 arrange_mix.py 拼好的配乐，一首歌一段地排击杀、渲染，最后接成一条。

  python src/edit/cine_parts.py <配乐.json> <输出目录> <素材根目录或回合目录…> [--plan-only] [--order 文件]

素材：HLAE 录制目录（record_meta.json + beauty/video.mp4）或标准回合目录（scene.json + record_result.json）。给根目录就自动找出所有录成功、击杀轴齐全的回合。
分配：回合先排好顺序（默认五杀和四杀穿插，每一段尽量以五杀收尾），然后一段一段地装——每段试着多装一个回合，装到 cine_montage.py 排不下为止。
每段的击杀都落在小节第 2、4 拍上，该段最后一杀落在段尾前的最后一个第 4 拍附近（中间段是段尾前 3 拍，最后一段是段尾前 1 拍），多余的拍数均匀摊开。
产物：<输出目录>/partN.mkv（各段）、parts.json（每段用了哪些回合、击杀时刻）、成片.mp4。
各段只渲染画面和游戏声（--bgm-gain 0），配乐在最后拼接时整条一次性铺上去，所以音乐在分段处不会断、不会有接缝。
"""
import argparse, json, os, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import hlae_round_io as hio


def _is_obs_round(d):
    return os.path.exists(os.path.join(d, "scene.json")) and os.path.exists(os.path.join(d, "record_result.json"))


def find_rounds(paths):
    """自动发现 HLAE 录制目录（record_meta.json + beauty/video.mp4）与标准回合目录（scene.json + record_result.json）。"""
    out, seen = [], set()
    for p in paths:
        p_abs = os.path.abspath(p)
        if _is_obs_round(p_abs) or hio.is_hlae_dir(p_abs):
            cand = [p_abs]
        else:
            cand = []
            for dp, ds, _ in os.walk(p_abs):
                ds.sort()
                if _is_obs_round(dp) or hio.is_hlae_dir(dp):
                    cand.append(dp)
                    ds[:] = []
                    continue
                for d in list(ds):
                    sub = os.path.join(dp, d)
                    if _is_obs_round(sub) or hio.is_hlae_dir(sub):
                        cand.append(sub)
                        ds.remove(d)
        for d in sorted(cand):
            if d in seen:
                continue
            seen.add(d)
            if hio.is_hlae_dir(d):
                info = hio.discover_hlae_round_info(d)
                if info:
                    out.append(info)
                continue
            rr = os.path.join(d, "record_result.json")
            if not os.path.exists(rr):
                continue
            x = (json.load(open(rr, encoding="utf-8")) or [{}])[0]
            sc = json.load(open(os.path.join(d, "scene.json"), encoding="utf-8"))
            if x.get("success") and x.get("output_path") and os.path.exists(x["output_path"]) and len(x.get("kill_markers") or []) >= len(sc["kills"]):
                span = (max(sc["kills"]) - min(sc["kills"])) / 64
                out.append({"dir": d, "kills": len(sc["kills"]), "span": round(span, 1), "mode": "obs"})
    return out


def default_order(rounds):
    """五杀、四杀穿插；同样杀数里，打得快的（首杀到末杀时间短）排前面。"""
    five = sorted((r for r in rounds if r["kills"] >= 5), key=lambda r: r["span"])
    four = sorted((r for r in rounds if r["kills"] < 5), key=lambda r: r["span"])
    out = []
    while five or four:
        if five:
            out.append(five.pop(0))
        if four:
            out.append(four.pop(0))
    return out


def run_part(mix, seg, i, n_seg, dirs, out, name, plan_only, extra):
    part = "only" if n_seg == 1 else "first" if i == 0 else "last" if i == n_seg - 1 else "middle"
    target = seg["beats"] - (1 if part in ("last", "only") else 3)
    cmd = [sys.executable, "-u", os.path.join(HERE, "cine_montage.py"), out, *dirs,
           "--bgm", mix, "--bpm", str(seg["bpm"]), "--first-beat", str(seg["start"]), "--music-beat", "0",
           "--accent", "backbeat", "--alt", "0.5", "--idle", "0.02", "--idle-pow", "2", "--max-gap", "16", "--first-min", "3", "--first-max", "9",
           "--part", part, "--part-beats", str(seg["beats"]), "--bgm-gain", "0", "--max-speed", "0.6", "--min-speed", "0.5", "--speed-cost", "0.6", "--post", "1", "--ramp", "1.0", "--targets=" + ",".join(["-"] * (len(dirs) - 1) + [str(target)]), "--name", name, *extra]
    if plan_only:
        cmd.append("--plan-only")
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", env={**os.environ, "PYTHONUTF8": "1"})
    return r.returncode, r.stdout + r.stderr


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mix_json")
    ap.add_argument("out")
    ap.add_argument("sources", nargs="+")
    ap.add_argument("--order", default="", help="一个文本文件，每行一个回合目录：按这个顺序用，不自动排")
    ap.add_argument("--max-per-part", type=int, default=12)
    ap.add_argument("--plan-only", action="store_true")
    ap.add_argument("--game-gain", type=float, default=1.6, help="游戏声音量（录像原声的倍数）")
    ap.add_argument("--music-gain", type=float, default=0.7, help="配乐音量（配乐文件已是 -14 LUFS）")
    ap.add_argument("--min-on", type=float, default=0.9, help="每段里至少这么大比例的击杀要踩在重音上；装太满就达不到")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    mj = json.load(open(a.mix_json, encoding="utf-8"))
    mix = os.path.join(os.path.dirname(os.path.abspath(a.mix_json)), mj["file"])
    rounds = find_rounds([os.path.abspath(s) for s in a.sources])
    if a.order:
        want = [os.path.abspath(l.strip()) for l in open(a.order, encoding="utf-8") if l.strip()]
        by = {os.path.abspath(r["dir"]): r for r in rounds}
        queue = [by[w] for w in want if w in by]
    else:
        queue = default_order(rounds)
    n_hlae = sum(1 for r in rounds if r.get("mode") == "hlae")
    print(f"[分段] 可用回合 {len(rounds)} 个（OBS {len(rounds) - n_hlae}，HLAE {n_hlae}；五杀 {sum(r['kills'] >= 5 for r in rounds)}，四杀 {sum(r['kills'] == 4 for r in rounds)}）；配乐 {mj['duration']:.1f} 秒 {len(mj['segments'])} 段", flush=True)
    segs, parts, used = mj["segments"], [], 0
    for i, seg in enumerate(segs):
        best, log = 0, ""
        for k in range(1, min(a.max_per_part, len(queue) - used) + 1):   # 一个一个加，记下最多能装几个
            rc, o = run_part(
                mix, seg, i, len(segs),
                [r["dir"] for r in queue[used:used + k]],
                os.path.join(a.out, f"_probe{i + 1}"), f"part{i + 1}.mkv",
                True, ["--game-gain", str(a.game_gain)],
            )
            if rc == 0:
                kl = [l for l in o.splitlines() if l.strip().startswith("击杀 ")]
                on = sum("重音分 1.00" in l for l in kl) / max(1, len(kl))
                if on >= a.min_on or not best:
                    best, log = k, o
        if not best:
            raise SystemExit(f"第 {i + 1} 段（{seg['label']}）一个回合都排不进去：\n{o[-600:]}")
        chosen = queue[used:used + best]
        used += best
        kills = [l.strip() for l in log.splitlines() if l.strip().startswith("击杀 ")]
        kicker, headline, sub = hio.format_chapter_title(i, seg, chosen)
        parts.append({"part": i + 1, "label": seg["label"], "start": seg["start"], "beats": seg["beats"], "bpm": seg["bpm"],
                      "chapter_card": {"kicker": kicker, "title": headline, "subtitle": sub},
                      "rounds": [{"dir": r["dir"], "kills": r["kills"], "span": r["span"], "mode": r.get("mode", "obs")} for r in chosen], "kill_lines": kills})
        print(f"  第 {i + 1} 段 {seg['start']:.1f}~{seg['end']:.1f}s（{seg['bpm']:.0f} BPM）：装 {best} 个回合 {[r['kills'] for r in chosen]}，{len(kills)} 个击杀 | {headline}", flush=True)
    json.dump({"mix": mix, "parts": parts, "unused": [r["dir"] for r in queue[used:]]}, open(os.path.join(a.out, "parts.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"[分段] 共用 {used} 个回合、{sum(len(p['kill_lines']) for p in parts)} 个击杀；没用上的 {len(queue) - used} 个", flush=True)
    if a.plan_only:
        return
    files = []
    for i, (seg, p) in enumerate(zip(segs, parts)):
        rc, o = run_part(mix, seg, i, len(segs), [r["dir"] for r in p["rounds"]], os.path.join(a.out, f"part{i + 1}"), f"part{i + 1}.mkv", False, ["--game-gain", str(a.game_gain)])
        open(os.path.join(a.out, f"part{i + 1}.log"), "w", encoding="utf-8").write(o)
        if rc:
            raise SystemExit(f"第 {i + 1} 段渲染失败：\n{o[-800:]}")
        files.append(os.path.join(a.out, f"part{i + 1}", f"part{i + 1}.mkv"))
        print(f"  第 {i + 1} 段渲染完成", flush=True)
    cmd = ["ffmpeg", "-v", "error", "-y"]
    for f in files:
        cmd += ["-i", f]
    dst, n = os.path.join(a.out, "成片.mp4"), len(files)
    total = sum(float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", f], capture_output=True, text=True).stdout) for f in files)
    fc = ("".join(f"[{i}:v][{i}:a]" for i in range(n)) + f"concat=n={n}:v=1:a=1[v][game];"
          f"[{n}:a]atrim=start={segs[0]['start']:.4f},asetpts=PTS-STARTPTS,aresample=48000,volume={a.music_gain},apad=whole_dur={total:.3f}[bg];"
          f"[game][bg]amix=inputs=2:duration=longest:normalize=0,atrim=0:{total:.3f},alimiter=limit=0.94:level=disabled,aresample=48000,"
          f"afade=t=out:st={total - 0.4:.3f}:d=0.4[a]")
    subprocess.run(cmd + ["-i", mix, "-filter_complex", fc, "-map", "[v]", "-map", "[a]", "-t", f"{total:.3f}", "-r", "30",
                          "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-c:a", "aac", "-b:a", "256k", "-movflags", "+faststart", dst], check=True)
    print(f"[分段] 成片 {dst}", flush=True)


if __name__ == "__main__":
    main()
