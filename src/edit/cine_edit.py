"""卡点快剪（社区的排法，照 clipforge 的 planRhythm 搬的，见 docs/社区调研_CS2集锦与卡点_20261126.md）：
一个击杀一个镜头——切镜正好在拍子上，开枪紧跟在切镜后 --pre 秒，然后是命中和倒地，一直放到下一个切点。不放找人和瞄准。

  .venv/Scripts/python src/edit/cine_edit.py <配乐.json> <输出目录> <素材根目录或回合目录…> [--plan-only]

规则：
  铺垫：成片开头 --intro 拍放第一个回合首杀之前的画面，最后 1 秒放慢一半，正好拖到第 --intro 拍（音乐炸开的那一拍），第一杀落在这一拍。
  每个击杀占 --per 拍（128 BPM 下 2 拍约 1 秒）；音乐最响的段落（按每拍响度排名，前 40%）一拍一杀。
  连杀拆开，一杀一镜；两杀间隔小于 0.22 秒的留在同一个镜头里。下一杀来得早、画面不够放满时，这个镜头放慢（最慢 0.25 倍）。
  音乐明显变安静的地方（最多每 12 拍一次）和全片最后一杀：击杀 → 放慢 → 倒放 → 再慢放一遍。
  每个击杀瞬间画面推近 + 提亮。切镜是硬切，没有甩镜模糊。
配乐.json 是 arrange_mix.py 的产物，整条当一首歌用，成片从配乐开头放起；配乐的第 --intro 拍要是音乐炸开的那一拍。
"""
import argparse, json, os, subprocess, sys
from concurrent.futures import ThreadPoolExecutor
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__)))); import _paths  # noqa: E401,E402  src 各子目录进 sys.path
import beat_montage as bm
import hlae_round_io as hio
import cine_impact as ci
from cine_parts import find_rounds, default_order

SR, FPS = 48000, 30


def beat_energy(mix, P, n):
    """每拍响度的排名（0 = 这段配乐里最安静，1 = 最响），前后各 8 拍平滑：要的是「哪一段响」，不是哪一拍响。"""
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", mix, "-ac", "1", "-ar", "22050", "-f", "f32le", "-"], capture_output=True).stdout
    x = np.frombuffer(raw, np.float32)
    e = np.array([np.sqrt((x[int(i * P * 22050):int((i + 1) * P * 22050)] ** 2).mean()) if int((i + 1) * P * 22050) <= len(x) else 0.0 for i in range(n)])
    es = np.array([e[max(0, i - 8):i + 9].mean() for i in range(n)])
    return es.argsort().argsort() / max(1, n - 1)


def render(seg, path, a):
    n, sp, d = seg["frames"], seg["speed"], seg["b"] - seg["a"]
    mix = max(1, min(12, int(round(sp * 2))))
    tm = f"tmix=frames={mix}," if mix > 1 else ""
    vol = a.game_gain * (0.6 if sp < 0.75 else 1.0)
    rv, ra = ("reverse,", "areverse,") if seg.get("reverse") else ("", "")
    fx = ""
    if seg.get("punch"):   # 这个片段里的冲击包络（时间是片段内的秒数，可以是负的：冲击从上一个片段开始）
        env = lambda var: "+".join(f"between({var}\\,{t:.3f}\\,{t + 0.35:.3f})*exp(-11*clip({var}-({t:.3f})\\,0\\,1))" for t in seg["punch"])
        if a.punch > 0:
            fx += (f",zoompan=z='1+{a.punch}*({env('(in/' + str(FPS) + ')')})':d=1:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
                   f":s={a.height * 16 // 9}x{a.height}:fps={FPS}")
        if a.flash > 0:
            fx += f",eq=brightness='{a.flash}*({env('t')})':contrast='1+{a.flash}*({env('t')})':eval=frame"
    audio_src = seg.get("audio_src") or ""
    has_sep_aud = bool(audio_src and os.path.abspath(audio_src) != os.path.abspath(seg["src"]) and os.path.isfile(audio_src))
    has_emb_aud = (not has_sep_aud) and hio.has_audio_stream(seg["src"])
    inputs = ["-ss", f"{max(0.0, seg['a']):.4f}", "-t", f"{d + 0.5:.4f}", "-i", seg["src"]]
    if has_sep_aud:
        inputs += ["-ss", f"{max(0.0, seg['a']):.4f}", "-t", f"{d + 0.5:.4f}", "-i", audio_src]
        ain = "[1:a]"
    elif has_emb_aud:
        ain = "[0:a]"
    else:
        ain = None
    v_fc = (f"[0:v]trim=duration={d:.4f},setpts=PTS-STARTPTS,{rv}{tm}setpts=PTS/{sp:.6f},fps={FPS},{seg['crop']}scale=-2:{a.height},"
            f"tpad=stop_mode=clone:stop_duration=0.5,trim=end_frame={n},setpts=PTS-STARTPTS{fx}[v];")
    if ain:
        a_fc = (f"{ain}aresample={SR},atrim=end={d:.4f},asetpts=PTS-STARTPTS,{ra}anull{ci.atempo(sp)},volume={vol:.3f},apad=whole_dur={n / FPS:.5f},"
                f"atrim=end={n / FPS:.5f},asetpts=PTS-STARTPTS[a]")
    else:
        a_fc = f"anullsrc=r={SR}:cl=stereo,atrim=end={n / FPS:.5f}[a]"
    subprocess.run(["ffmpeg", "-v", "error", "-y", *inputs, "-filter_complex", v_fc + a_fc,
                    "-map", "[v]", "-map", "[a]", "-r", str(FPS), "-c:v", "libx264", "-preset", "veryfast", "-crf", "12", "-pix_fmt", "yuv420p",
                    "-c:a", "pcm_s16le", path], check=True)


def plan_rounds(rounds, a, P, budget, energy=None):
    """纯规划逻辑（HLAE 与标准回合目录通用），可独立调用。"""
    if energy is None:
        energy = np.linspace(0.4, 0.9, max(16, budget + 32))
    E = lambda k: float(energy[min(max(0, int(k)), len(energy) - 1)])
    avg = lambda k: sum(E(k + d) for d in range(4)) / 4
    round_idx = {id(r): idx for idx, r in enumerate(rounds)}

    def plan(rs):
        segs, punches, cuts, slows = [], [], [], []
        add = lambda r, sa, sb, t0, t1, rev=False: segs.append({
            "r": round_idx[id(r)],
            "src": r["src"],
            "audio_src": r.get("audio_src", r["src"]),
            "crop": r["crop"],
            "a": sa,
            "b": sb,
            "t0": t0,
            "t1": t1,
            "reverse": rev,
        })
        r0 = rs[0]
        k0t = min(r0["t"])
        T = a.intro * P
        cutin = k0t - a.pre
        slow_out = min(2.0, T * 0.5)
        slow_src = slow_out * 0.5
        if cutin - slow_src - (T - slow_out) < 0.05:
            raise SystemExit(f"第一个回合首杀前的画面不够 {a.intro} 拍铺垫")
        if T - slow_out > 0.02:
            add(r0, cutin - slow_src - (T - slow_out), cutin - slow_src, 0.0, T - slow_out)
        add(r0, cutin - slow_src, cutin, T - slow_out, T)
        k, last_slow, nk = a.intro, -99, 0
        flat = [(r, t) for r in rs for t in sorted(r["t"])]
        i = 0
        while i < len(flat):
            r, kt = flat[i]
            j = i
            while j + 1 < len(flat) and flat[j + 1][0] is r and flat[j + 1][1] - flat[j][1] < 0.22:
                j += 1
            nxt = flat[j + 1][1] if j + 1 < len(flat) and flat[j + 1][0] is r else None
            is_last = j == len(flat) - 1
            quiet = k - last_slow >= 12 and k - a.intro >= 6 and avg(k - 3) >= 0.5 and avg(k + a.per) <= avg(k - 3) - 0.22
            t0 = k * P
            cuts.append(t0)
            for q in range(i, j + 1):
                punches.append(t0 + a.pre + (flat[q][1] - kt))
            nk += j - i + 1
            if is_last or (quiet and nxt is None):
                n = 4 if is_last else 3
                end, t = (k + n) * P, t0
                def seg(sa, sb, sp, rev=False):
                    nonlocal t
                    add(r, sa, sb, t, t + (sb - sa) / sp, rev)
                    t += (sb - sa) / sp
                seg(kt - a.pre, kt + 0.1, 1.0)
                seg(kt + 0.1, kt + 0.16, 0.7)
                seg(kt + 0.16, kt + 0.22, 0.5)
                seg(kt + 0.12, kt + 0.22, 0.6, True)
                seg(kt, kt + 0.12, 1.0, True)
                seg(kt - 0.12, kt, 0.6, True)
                need = max(0.05, end - t)
                sp = min(0.35, max(0.25, (r["dur"] - 0.05 - (kt - 0.12)) / need))
                punches.append(t + 0.12 / sp)
                b_end = min(r["dur"] - 0.02, kt - 0.12 + need * sp)
                add(r, kt - 0.12, max(kt - 0.08, b_end), t, end)
                slows.append(t0)
                last_slow = k
                k += n
            else:
                n = 1 if (a.per > 1 and E(k) >= a.loud) else a.per
                end = (k + n) * P
                tail = end - t0 - a.pre
                left = max(0.04, (nxt - a.pre - 0.02 if nxt is not None else r["dur"] - 0.05) - kt)
                sp = 1.0 if left >= tail else max(0.25, left / tail)
                add(r, kt - a.pre, kt, t0, t0 + a.pre)
                add(r, kt, min(r["dur"] - 0.02, kt + tail * sp), t0 + a.pre, end)
                k += n
            i = j + 1
        return {"segs": segs, "punches": punches, "cuts": cuts, "slows": slows, "end_beat": k, "kills": nk}

    use = list(rounds)
    while len(use) > 1 and plan(use)["end_beat"] > budget:
        use.pop()
    pl = plan(use)
    fr = lambda t: int(round(t * FPS))
    for s in pl["segs"]:
        s["frames"] = fr(s["t1"]) - fr(s["t0"])
        s["speed"] = (s["b"] - s["a"]) / (s["frames"] / FPS) if s["frames"] > 0 else 1.0
    segs = [s for s in pl["segs"] if s["frames"] > 0]
    for s in segs:
        s0, s1 = fr(s["t0"]) / FPS, fr(s["t1"]) / FPS
        s["punch"] = [round(t - s0, 4) for t in pl["punches"] if t < s1 and t + 0.35 > s0]
    live = pl["end_beat"] * P
    total = live + 4 * P
    return {
        "bpm": 60 / P,
        "beat_sec": P,
        "total": total,
        "live": live,
        "end_beat": pl["end_beat"],
        "kills": pl["kills"],
        "used_rounds": use,
        "rounds": [r["dir"] for r in use],
        "unused": [r["dir"] for r in rounds[len(use):]],
        "cuts": pl["cuts"],
        "punches": pl["punches"],
        "slows": pl["slows"],
        "segs": segs,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mix_json")
    ap.add_argument("out")
    ap.add_argument("sources", nargs="+")
    ap.add_argument("--order", default="")
    ap.add_argument("--intro", type=int, default=16, help="铺垫几拍；第一杀落在这一拍上")
    ap.add_argument("--per", type=int, default=2, help="一个击杀占几拍")
    ap.add_argument("--loud", type=float, default=0.6, help="响度排名高于这个值的拍子一拍一杀（1 = 关掉）")
    ap.add_argument("--pre", type=float, default=0.07, help="切镜后多少秒是击杀")
    ap.add_argument("--end-beats", type=int, default=0, help="最后一个切点最晚在第几拍（0 = 配乐的拍数）")
    ap.add_argument("--game-gain", type=float, default=1.6)
    ap.add_argument("--music-gain", type=float, default=0.7)
    ap.add_argument("--punch", type=float, default=0.07)
    ap.add_argument("--flash", type=float, default=0.14)
    ap.add_argument("--height", type=int, default=1080)
    ap.add_argument("--scope-h", type=int, default=872)
    ap.add_argument("--scope-y", type=int, default=84)
    ap.add_argument("--offset", type=float, default=-0.12)
    ap.add_argument("--feed-lead", type=float, default=0.075)
    ap.add_argument("--tick-rate", type=int, default=64)
    ap.add_argument("--tp", default="")
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--plan-only", action="store_true")
    ap.add_argument("--reuse", action="store_true")
    ap.add_argument("--name", default="成片.mp4")
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)
    mj = json.load(open(a.mix_json, encoding="utf-8"))
    mix = os.path.join(os.path.dirname(os.path.abspath(a.mix_json)), mj["file"])
    P = 60.0 / mj["segments"][0]["bpm"]
    budget = a.end_beats or int(sum(s["beats"] for s in mj["segments"]))
    energy = beat_energy(mix, P, budget + 32)
    found = find_rounds([os.path.abspath(s) for s in a.sources])
    if a.order:
        want = [os.path.abspath(l.strip()) for l in open(a.order, encoding="utf-8") if l.strip()]
        by = {os.path.abspath(r["dir"]): r for r in found}
        queue = [by[w] for w in want if w in by]
    else:
        queue = default_order(found)
    rounds = [ci.load(q["dir"], a) for q in queue]
    pl = plan_rounds(rounds, a, P, budget, energy=energy)
    use, segs, live, total = pl["used_rounds"], pl["segs"], pl["live"], pl["total"]
    one = sum(1 for x, y in zip(pl["cuts"], pl["cuts"][1:]) if y - x < 1.5 * P)
    plan_json = {k: pl[k] for k in ("bpm", "beat_sec", "total", "rounds", "unused", "cuts", "punches", "slows", "segs")}
    json.dump(plan_json, open(os.path.join(out, "edit_plan.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    sp = [s["speed"] for s in segs if not s["reverse"]]
    print(f"[卡点快剪] {len(use)} 个回合 {pl['kills']} 个击杀 → {len(pl['cuts'])} 个镜头，切点全在拍子上；铺垫 {a.intro} 拍，第一杀在 {a.intro * P:.2f} 秒；"
          f"一拍一杀的镜头 {one} 个，其余 {a.per} 拍一杀；慢放倒放 {len(pl['slows'])} 处（{' '.join(f'{t:.1f}s' for t in pl['slows'])}）；"
          f"被放慢的镜头 {sum(1 for v in sp if v < 0.9)} 个，最慢 {min(sp):.2f} 倍；画面 {live:.1f} 秒，全片 {total:.1f} 秒；没用上的回合 {len(rounds) - len(use)} 个")
    if a.plan_only:
        return
    dst = os.path.join(out, a.name)
    pd = os.path.join(out, "pieces")
    os.makedirs(pd, exist_ok=True)
    paths = [os.path.join(pd, f"p{i:04d}.mkv") for i in range(len(segs))]
    with ThreadPoolExecutor(a.jobs) as ex:
        list(ex.map(lambda ip: None if (a.reuse and os.path.exists(ip[1]) and os.path.getsize(ip[1]) > 1000) else render(ip[0], ip[1], a), zip(segs, paths)))
    lst = os.path.join(out, "pieces.txt")
    open(lst, "w", encoding="utf-8").write("".join(f"file '{p.replace(chr(92), '/')}'\n" for p in paths))
    bar = (a.height - a.scope_h) // 2
    grade = "eq=contrast=1.10:saturation=1.14:brightness=-0.015,colorbalance=rm=0.05:gm=0.01:bm=-0.05:rh=0.04:bh=-0.04,vignette=PI/4.6,"
    fade = 3 * P
    fc = (f"[0:v]fps={FPS},crop=iw:{a.scope_h}:0:{a.scope_y},{grade}pad=iw:{a.height}:0:{bar}:black,"
          f"tpad=stop_mode=clone:stop_duration={total - live + 0.3:.3f},fade=t=in:st=0:d=0.6,fade=t=out:st={total - fade:.3f}:d={fade:.3f}[v];"
          f"[0:a]aresample={SR},apad=whole_dur={total:.3f}[game];"
          f"[1:a]atrim=start={mj['segments'][0]['start']:.4f},asetpts=PTS-STARTPTS,aresample={SR},volume={a.music_gain},apad=whole_dur={total:.3f}[bg];"
          f"[game][bg]amix=inputs=2:duration=longest:normalize=0,atrim=0:{total:.3f},alimiter=limit=0.94:level=disabled,aresample={SR},"
          f"afade=t=out:st={total - 1.6:.3f}:d=1.6[a]")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst, "-i", mix, "-filter_complex", fc, "-map", "[v]", "-map", "[a]",
                    "-t", f"{total:.3f}", "-r", str(FPS), "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "256k", "-movflags", "+faststart", dst], check=True)
    print(f"[卡点快剪] 成片 {dst}")


if __name__ == "__main__":
    main()
