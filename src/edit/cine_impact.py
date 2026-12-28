"""参考片式剪法（见 docs/参考片蒸馏_Echoes_of_2017.md）：每个回合是一条连续镜头，只把其中几个「冲击点」卡在小节第 1 拍上，
冲击点之前快进冲进小节线，到点转慢动作；切镜只在小节线上；冲击瞬间画面推近 + 提亮。其余击杀按自然时间带过，不强行踩点。

  .venv/Scripts/python src/edit/cine_impact.py <配乐.json> <输出目录> <素材根目录或回合目录…> [--plan-only] [--tp 第三人称素材根目录]

配乐.json 是 arrange_mix.py 的产物（只用到 file、segments 里的 bpm / start / beats，整条当一首歌用）。
时间轴（单位：拍，一小节 4 拍）：
  换回合：小节线上切入 → 引入 --lead 拍（最后 2 拍 = 1.5 拍快进 + 0.5 拍原速）→ 冲击点（小节第 1 拍）
  冲击点之后：1 拍慢动作 → 原速 → 1.5 拍快进 + 0.5 拍原速 → 下一个冲击点（隔 1~3 小节，取变速最自然的）
  两个冲击点隔太久：慢动作 + 3 拍原速，在小节线上跳切，再用 4 拍引入下一个冲击点
  回合结束：慢动作 + 3 拍原速，小节线上切到下一回合
冲击点的选法：回合第一杀一定是；之后每个离上一个冲击点至少 --min-gap 拍的击杀是。
--tp：第三人称素材（cine_tp_record.py 录的），目录结构 <根>/<对局目录名>/<rNN>/k<击杀tick>/{clip.mp4, tp.json}；有的话冲击点后的慢动作换成第三人称镜头。
"""
import argparse, json, math, os, subprocess, sys
from concurrent.futures import ThreadPoolExecutor
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__)))); import _paths  # noqa: E401,E402  src 各子目录进 sys.path
import beat_montage as bm
import hlae_round_io as hio
from cine_parts import find_rounds, default_order

SR, FPS = 48000, 30


def load(d, a):
    if hio.is_hlae_dir(d):
        return hio.load_hlae_round(
            d,
            tp_dir=getattr(a, "tp", ""),
            feed_lead=getattr(a, "feed_lead", 0.075),
            offset=getattr(a, "offset", 0.0),
        )
    r = bm.load_round(d)
    cache = os.path.join(d, "kill_at.json")
    if os.path.exists(cache) and not os.path.exists(os.path.join(d, "kill_fix.json")):
        c = bm.jload(cache)
        r["crop"], r["at"] = c["crop"], {int(k): v for k, v in c["at"].items()}
    else:
        r["crop"] = bm.crop_of(r["src"])
        bm.refine(r, a)
        if r.get("at"):
            json.dump({"crop": r["crop"], "at": r["at"]}, open(cache, "w", encoding="utf-8"))
    r["t"] = [r.get("at", {}).get(k, bm.axis_time(r, k, a)) for k in r["kills"]]
    r["audio_src"] = r["src"]
    r["has_audio"] = True
    r["is_hlae"] = False
    r["tp"] = {}
    if getattr(a, "tp", ""):
        base = os.path.join(a.tp, os.path.basename(os.path.dirname(d)), os.path.basename(d))
        for k in r["kills"]:
            j = os.path.join(base, f"k{k}", "tp.json")
            if os.path.exists(j):
                x = bm.jload(j)
                if x.get("ok") and os.path.exists(x["src"]):
                    r["tp"][k] = x
    return r


def build_round(r, B0, a, P, first):
    """一个回合排成一串片段。返回 None = 这个回合的画面不够按规则排。"""
    ks = sorted(zip(r["t"], r["kills"]))
    imp = [ks[0]]
    for t, k in ks[1:]:
        if t - imp[-1][0] >= a.min_gap * P:
            imp.append((t, k))
    pieces, cuts, impacts = [], [], []
    add = lambda sa, sb, b0, b1, kind, src=None, crop=None, audio_src=None: pieces.append(
        {"src": src or r["src"], "audio_src": r.get("audio_src", r["src"]) if audio_src is None else audio_src,
         "crop": r["crop"] if crop is None else crop, "a": sa, "b": sb, "b0": b0, "b1": b1, "kind": kind})

    def lead(T, b0, L, lower):   # L 拍引入，冲击点在 b0+L
        need = (L - 2) * P + 1.5 * P * a.surge + 0.5 * P
        if T - need >= lower:
            s1 = T - 0.5 * P
            s0 = s1 - 1.5 * P * a.surge
            add(s0 - (L - 2) * P, s0, b0, b0 + L - 2, "normal")
            add(s0, s1, b0 + L - 2, b0 + L - 0.5, "surge")
            add(s1, T, b0 + L - 0.5, b0 + L, "normal")
            return True
        if T - L * P >= lower:   # 画面不够快进：整段原速
            add(T - L * P, T, b0, b0 + L, "normal")
            return True
        return False

    def after(T, k, B, x):   # 冲击点之后：1 拍慢动作 + x 拍原速；有第三人称素材且 x>=2 时，前 3 拍换成第三人称
        tp = r["tp"].get(k)
        if tp and x >= 2:
            s = max(0.0, tp["t"] - a.tp_pre)
            add(s, s + 3 * P * a.tp_speed, B, B + 3, "tp", src=tp["src"], crop="", audio_src=tp.get("audio_src", tp["src"]))
            cuts.append({"beat": B, "kind": "tp-in"})
            cuts.append({"beat": B + 3, "kind": "tp-out"})
            add(T + a.slow * P + 2 * P, T + a.slow * P + x * P, B + 3, B + 1 + x, "normal")
        else:
            add(T, T + a.slow * P, B, B + 1, "slow")
            add(T + a.slow * P, T + a.slow * P + x * P, B + 1, B + 1 + x, "normal")
        return T + a.slow * P + x * P

    L = a.lead_first if first else a.lead
    if not lead(imp[0][0], B0, L, 0.05):
        return None
    B = B0 + L
    for i, (T, k) in enumerate(imp):
        impacts.append({"beat": B, "tick": k})
        if i == len(imp) - 1:
            room = r["dur"] - 0.05 - (T + a.slow * P)
            if room < 3 * P * 0.20:
                return None
            end = after(T, k, B, 3) if room >= 3 * P else None
            if end is None:   # 杀后画面不够 3 拍原速：把剩下的画面放慢铺满
                add(T, T + a.slow * P, B, B + 1, "slow")
                add(T + a.slow * P, min(r["dur"] - 0.02, T + a.slow * P + room), B + 1, B + 4, "slow")
            B += 4
            break
        Tn = imp[i + 1][0]
        g = Tn - T
        best = None
        for n in (1, 2, 3):
            x = 4 * n - 3
            v = (g / P - a.slow - 0.5 - x) / 1.5
            if a.vmin <= v <= a.vmax:
                cost = abs(math.log2(v / a.surge)) + 0.2 * n
                if best is None or cost < best[0]:
                    best = (cost, n, x, v)
        if best:
            _, n, x, v = best
            s = after(T, k, B, x)
            add(s, s + 1.5 * P * v, B + 1 + x, B + 2.5 + x, "surge" if v > 1.15 else "normal")
            add(s + 1.5 * P * v, Tn, B + 2.5 + x, B + 4 * n, "normal")
            B += 4 * n
        else:   # 隔得太久：小节线上跳切
            s = after(T, k, B, 3)
            cuts.append({"beat": B + 4, "kind": "jump"})
            if not lead(Tn, B + 4, 4, s):
                return None
            B += 8
    return {"pieces": pieces, "cuts": cuts, "impacts": impacts, "end": B}


def atempo(sp):
    out, x = [], sp
    while x > 2.0:
        out.append("atempo=2.0")
        x /= 2.0
    while x < 0.5:
        out.append("atempo=0.5")
        x /= 0.5
    if abs(x - 1) > 1e-4:
        out.append(f"atempo={x:.6f}")
    return "".join("," + f for f in out)


def render_piece(p, path, a):
    n, sp = p["frames"], p["speed"]
    mix = max(1, min(12, int(round(sp * 2))))   # 60 帧素材出 30 帧：原速混 2 帧，快进按倍数多混（运动模糊），慢动作不混
    tm = f"tmix=frames={mix}," if mix > 1 else ""
    vol = 0.0 if sp > 2.0 else a.game_gain * (0.6 if sp < 0.75 else 1.0)
    d = p["b"] - p["a"]
    audio_src = p.get("audio_src") or ""
    has_sep_aud = bool(audio_src and os.path.abspath(audio_src) != os.path.abspath(p["src"]) and os.path.isfile(audio_src))
    has_emb_aud = (not has_sep_aud) and hio.has_audio_stream(p["src"])
    inputs = ["-ss", f"{max(0.0, p['a']):.4f}", "-t", f"{d + 0.5:.4f}", "-i", p["src"]]
    if has_sep_aud:
        inputs += ["-ss", f"{max(0.0, p['a']):.4f}", "-t", f"{d + 0.5:.4f}", "-i", audio_src]
        ain = "[1:a]"
    elif has_emb_aud:
        ain = "[0:a]"
    else:
        ain = None
    v_fc = (f"[0:v]{tm}setpts=(PTS-STARTPTS)/{sp:.6f},fps={FPS},{p['crop']}scale=-2:{a.height},tpad=stop_mode=clone:stop_duration=0.5,"
            f"trim=end_frame={n},setpts=PTS-STARTPTS[v];")
    if ain:
        a_fc = (f"{ain}aresample={SR},atrim=end={d:.4f},asetpts=PTS-STARTPTS{atempo(sp)},volume={vol:.3f},apad=whole_dur={n / FPS:.5f},"
                f"atrim=end={n / FPS:.5f},asetpts=PTS-STARTPTS[a]")
    else:
        a_fc = f"anullsrc=r={SR}:cl=stereo,atrim=end={n / FPS:.5f}[a]"
    subprocess.run(["ffmpeg", "-v", "error", "-y", *inputs, "-filter_complex", v_fc + a_fc,
                    "-map", "[v]", "-map", "[a]", "-r", str(FPS), "-c:v", "libx264", "-preset", "veryfast", "-crf", "12", "-pix_fmt", "yuv420p",
                    "-c:a", "pcm_s16le", path], check=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mix_json")
    ap.add_argument("out")
    ap.add_argument("sources", nargs="+")
    ap.add_argument("--order", default="", help="文本文件，每行一个回合目录：按这个顺序用")
    ap.add_argument("--tp", default="", help="第三人称素材根目录")
    ap.add_argument("--lead", type=float, default=4, help="换回合后到第一个冲击点几拍")
    ap.add_argument("--lead-first", type=float, default=8, help="全片第一个冲击点前几拍")
    ap.add_argument("--min-gap", type=float, default=2.8, help="两个冲击点在真实时间里至少隔几拍")
    ap.add_argument("--surge", type=float, default=2.2, help="冲击点前快进的倍速")
    ap.add_argument("--vmin", type=float, default=0.6)
    ap.add_argument("--vmax", type=float, default=3.5)
    ap.add_argument("--slow", type=float, default=0.4, help="冲击点后慢动作的倍速")
    ap.add_argument("--tp-speed", type=float, default=0.5, help="第三人称镜头的倍速")
    ap.add_argument("--tp-pre", type=float, default=0.08, help="第三人称镜头从击杀前几秒开始")
    ap.add_argument("--tail", type=float, default=6, help="全片最后一个冲击点后慢动作几拍")
    ap.add_argument("--game-gain", type=float, default=1.6)
    ap.add_argument("--music-gain", type=float, default=0.7)
    ap.add_argument("--punch", type=float, default=0.06, help="冲击瞬间画面推近多少（0 = 不推）")
    ap.add_argument("--flash", type=float, default=0.14, help="冲击瞬间提亮多少（0 = 不提亮）")
    ap.add_argument("--height", type=int, default=1080)
    ap.add_argument("--scope-h", type=int, default=872)
    ap.add_argument("--scope-y", type=int, default=84)
    ap.add_argument("--offset", type=float, default=-0.12)
    ap.add_argument("--feed-lead", type=float, default=0.075)
    ap.add_argument("--tick-rate", type=int, default=64)
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--plan-only", action="store_true")
    ap.add_argument("--reuse", action="store_true", help="片段文件已存在就不重切（排法没变、只改了最后合成的参数时用）")
    ap.add_argument("--name", default="成片.mp4")
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)
    mj = json.load(open(a.mix_json, encoding="utf-8"))
    mix = os.path.join(os.path.dirname(os.path.abspath(a.mix_json)), mj["file"])
    seg0 = mj["segments"][0]
    P = 60.0 / seg0["bpm"]
    budget = int(sum(s["beats"] for s in mj["segments"]))   # 配乐里能用的拍数（歌在这之后收尾）
    found = find_rounds([os.path.abspath(s) for s in a.sources])
    if a.order:
        want = [os.path.abspath(l.strip()) for l in open(a.order, encoding="utf-8") if l.strip()]
        by = {os.path.abspath(r["dir"]): r for r in found}
        queue = [by[w] for w in want if w in by]
    else:
        queue = default_order(found)
    pieces, cuts, impacts, used, loaded_rounds, skipped, cur = [], [], [], [], [], [], 0.0
    for q in queue:
        r = load(q["dir"], a)
        res = build_round(r, cur, a, P, not used)
        if res is None:
            skipped.append((q["dir"], "画面不够"))
            continue
        if res["end"] > budget:
            skipped.append((q["dir"], "放不下"))
            continue
        if used:
            cuts.append({"beat": cur, "kind": "round"})
        ri = len(used)
        for p in res["pieces"]:
            p["r"] = ri
        pieces += res["pieces"]
        cuts += res["cuts"]
        impacts += [{**i, "round": ri} for i in res["impacts"]]
        used.append({"dir": q["dir"], "kills": q["kills"], "b0": cur, "b1": res["end"], "t": r["t"], "tp": sorted(r["tp"]), "mode": "hlae" if r.get("is_hlae") else "obs"})
        loaded_rounds.append(r)
        cur = res["end"]
    if not used:
        raise SystemExit("一个回合都排不进去")
    # 片尾：最后一个冲击点之后改成长慢动作，然后黑场
    last = impacts[-1]["beat"]
    tail_src = [p for p in pieces if p["b0"] >= last and p["kind"] != "tp"]
    pieces = [p for p in pieces if p["b0"] < last]
    T = tail_src[0]["a"]
    tail_dur_max = loaded_rounds[tail_src[0]["r"]]["dur"] - 0.02 if 0 <= tail_src[0]["r"] < len(loaded_rounds) else (T + a.tail * P * 0.35)
    tail_b = max(T + 0.06, min(tail_dur_max, T + a.tail * P * 0.35))
    pieces.append({**tail_src[0], "a": T, "b": tail_b, "b0": last, "b1": last + a.tail, "kind": "slow"})
    cuts = [c for c in cuts if c["beat"] < last]
    end_b = last + a.tail
    shift = max(0, int((budget + 4 - end_b) // 4) * 4)   # 配乐往后挪几拍开始，让歌的结尾对上片尾
    total = (end_b + 2) * P
    fr = lambda b: int(round(b * P * FPS))
    for p in pieces:
        p["frames"] = fr(p["b1"]) - fr(p["b0"])
        p["speed"] = (p["b"] - p["a"]) / (p["frames"] / FPS) if p["frames"] > 0 else 1.0
    pieces = [p for p in pieces if p["frames"] > 0]
    for i in impacts:
        i["t"] = round(fr(i["beat"]) / FPS, 4)
    for c in cuts:
        c["t"] = round(fr(c["beat"]) / FPS, 4)
    plan = {"bpm": seg0["bpm"], "beat_sec": P, "music_shift_beats": shift, "total": total, "rounds": used, "impacts": impacts, "cuts": cuts,
            "pieces": pieces, "skipped": skipped}
    json.dump(plan, open(os.path.join(out, "impact_plan.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    kills = sum(u["kills"] for u in used)
    print(f"[冲击点] {len(used)} 个回合 {kills} 个击杀，其中冲击点 {len(impacts)} 个（全在小节第 1 拍），切镜 {len(cuts)} 处（全在小节线上）；"
          f"画面 {end_b * P:.1f} 秒，全片 {total:.1f} 秒；配乐从第 {shift} 拍开始放；第三人称镜头 {sum(p['kind'] == 'tp' for p in pieces)} 个")
    for u in used:
        im = [i["beat"] for i in impacts if i["round"] == used.index(u)]
        print(f"  {os.path.basename(os.path.dirname(u['dir']))}/{os.path.basename(u['dir'])}  {u['kills']} 杀  第 {u['b0']:g}~{u['b1']:g} 拍  冲击点在第 {' '.join(f'{b:g}' for b in im)} 拍")
    sp = [p["speed"] for p in pieces if p["kind"] == "surge"]
    print(f"  快进段 {len(sp)} 个，倍速 {min(sp or [0]):.2f}~{max(sp or [0]):.2f}；没用上的回合 {len(skipped)} 个：{[(os.path.basename(os.path.dirname(d)) + '/' + os.path.basename(d), why) for d, why in skipped]}")
    if a.plan_only:
        return
    dst = os.path.join(out, a.name)
    pd = os.path.join(out, "pieces")
    os.makedirs(pd, exist_ok=True)
    paths = [os.path.join(pd, f"p{i:04d}.mkv") for i in range(len(pieces))]
    with ThreadPoolExecutor(a.jobs) as ex:
        list(ex.map(lambda ip: None if (a.reuse and os.path.exists(ip[1]) and os.path.getsize(ip[1]) > 1000) else render_piece(ip[0], ip[1], a), zip(pieces, paths)))
    lst = os.path.join(out, "pieces.txt")
    open(lst, "w", encoding="utf-8").write("".join(f"file '{p.replace(chr(92), '/')}'\n" for p in paths))
    live = sum(p["frames"] for p in pieces) / FPS
    # 冲击瞬间的包络：到点 = 1，约 0.3 秒衰减完。按帧号算（n/30），不依赖各版本 ffmpeg 的时间变量
    env = lambda var: "+".join(f"between({var},{i['t']:.3f},{i['t'] + 0.4:.3f})*exp(-10*clip({var}-{i['t']:.3f}\\,0\\,1))" for i in impacts)
    near = lambda w, kinds: "+".join(f"lt(abs(t-{c['t']:.4f})\\,{w})" for c in cuts if c["kind"] in kinds) or "0"
    whip = (f"gblur=sigma=22:sigmaV=0.3:steps=2:enable='{near(0.105, ('round', 'jump'))}',"
            f"gblur=sigma=60:sigmaV=0.3:steps=2:enable='{near(0.04, ('round', 'jump'))}',")
    punch = (f"zoompan=z='1+{a.punch}*({env('(in/' + str(FPS) + ')')})':d=1:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={a.height * 16 // 9}x{a.height}:fps={FPS},"
             if a.punch > 0 else "")
    flash = f"eq=brightness='{a.flash}*({env('t')})':contrast='1+{a.flash}*({env('t')})':eval=frame," if a.flash > 0 else ""
    bar = (a.height - a.scope_h) // 2
    grade = ("eq=contrast=1.10:saturation=1.14:brightness=-0.015,colorbalance=rm=0.05:gm=0.01:bm=-0.05:rh=0.04:bh=-0.04,vignette=PI/4.6,")
    fade = 3 * P
    fc = (f"[0:v]fps={FPS},{whip}{punch}{flash}crop=iw:{a.scope_h}:0:{a.scope_y},{grade}pad=iw:{a.height}:0:{bar}:black,"
          f"tpad=stop_mode=clone:stop_duration={max(0.0, total - live) + 0.2:.3f},fade=t=in:st=0:d=0.3,fade=t=out:st={total - fade:.3f}:d={fade:.3f}[v];"
          f"[0:a]aresample={SR},apad=whole_dur={total:.3f}[game];"
          f"[1:a]atrim=start={seg0['start'] + shift * P:.4f},asetpts=PTS-STARTPTS,aresample={SR},volume={a.music_gain},apad=whole_dur={total:.3f}[bg];"
          f"[game][bg]amix=inputs=2:duration=longest:normalize=0,atrim=0:{total:.3f},alimiter=limit=0.94:level=disabled,aresample={SR},"
          f"afade=t=out:st={total - 1.0:.3f}:d=1.0[a]")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst, "-i", mix, "-filter_complex", fc, "-map", "[v]", "-map", "[a]",
                    "-t", f"{total:.3f}", "-r", str(FPS), "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "256k", "-movflags", "+faststart", dst], check=True)
    print(f"[冲击点] 成片 {dst}")


if __name__ == "__main__":
    main()
