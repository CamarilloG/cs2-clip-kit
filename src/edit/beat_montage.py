"""纯音乐卡点集锦：用已经录好的回合录像重剪，击杀落在拍上、切镜落在拍上，不要解说。不重新录制。

  .venv/Scripts/python src/edit/beat_montage.py <输出目录> <回合目录1> <回合目录2> ... [--bgm 曲子] [--bpm 150 --first-beat 0.225]

每个回合目录里要有 scene.json（kills：击杀 tick）和 record_result.json（录像路径 + kill_markers 击杀轴）。
回合按给的顺序排。产物：beat_plan.json（每个击杀落在第几拍、每段的变速）、成片_卡点.mp4（击杀处带一下闪白）、
成片_卡点_无闪白.mp4。

排法（单位是拍，150 BPM 时一拍 0.4 秒 = 60 帧下整 24 帧，所以切点和击杀点都落在整帧上）：
- 孤立击杀：杀前 4 拍、杀后 2 拍，相邻两杀隔 6 拍，击杀交替落在小节的第 1、3 拍；
- 换回合后的第一杀、全片最后一杀落在小节第 1 拍（多出来的拍数加在杀前）；
- 连杀（真实间隔不超过 --cont 秒）不跳剪：两杀之间微调速，把间隔拉到整拍（做不到就半拍），变速幅度不超过 --max-speed；
- 片尾：最后一杀后原速再放 4 拍，然后定格 4 拍渐黑，音乐同时淡出。
换曲子要重新量 --bpm 和 --first-beat（第一拍在曲子里的秒数），以及循环用的拍段 --loop-from / --loop-to。
"""
import argparse, itertools, json, math, os, re, subprocess, sys, wave
import numpy as np

SR, FPS = 48000, 60


def jload(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def dur(p):
    return float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", p],
                                capture_output=True, text=True).stdout)


def load_round(d):
    scene, res = jload(os.path.join(d, "scene.json")), jload(os.path.join(d, "record_result.json"))
    res = res[0] if isinstance(res, list) else res
    segs = [(int(m["tick"]), float(m["video_sec"])) for m in res.get("kill_markers") or [] if m.get("tick") is not None]
    if not segs:
        raise SystemExit(f"{d}：录制结果里没有击杀轴（kill_markers），没法按 tick 剪")
    src = res["output_path"]
    if not os.path.exists(src):
        raise SystemExit(f"{d}：录像不在了 {src}")
    return {"dir": d, "kills": sorted(int(k) for k in scene["kills"]), "segs": segs, "src": src, "dur": dur(src)}


def plan(rounds, a):
    P, TR = 60.0 / a.bpm, a.tick_rate
    if abs(P * FPS / 2 - round(P * FPS / 2)) > 1e-6:
        print(f"[卡点] {a.bpm:g} BPM 下半拍不是整帧，切点和击杀点各有不超过半帧的取整误差（不累积）")

    def rec(r, tick):  # 击杀在录像里的秒数：有画面实测值用实测值，没有就按击杀轴换算
        return r["at"][tick] if tick in r.get("at", {}) else axis_time(r, tick, a)

    def beats_for(gaps):  # 连杀里每个间隔拉成几拍：整拍优先，变速越小越好
        cands = []
        for g in gaps:
            c = [n / 2 for n in range(1, 400) if abs(g / (n / 2 * P) - 1) <= a.max_speed]
            cands.append(c or [max(0.5, round(g / P * 2) / 2)])
        best = None
        for combo in itertools.product(*cands):
            pos = cost = 0.0
            for g, n in zip(gaps, combo):
                pos += n
                cost += (0 if pos % 2 == 0 else 0.35 if pos % 1 == 0 else 1.0) + 4 * abs(g / (n * P) - 1)
            if best is None or cost < best[0]:
                best = (cost, combo)
        return list(best[1])

    clusters = []  # 一个连续镜头：同一回合里挨得近的几个击杀
    for ri, r in enumerate(rounds):
        cur = [r["kills"][0]]
        for k in r["kills"][1:]:
            if (k - cur[-1]) / TR <= a.cont:
                cur.append(k)
            else:
                clusters.append((ri, cur))
                cur = [k]
        clusters.append((ri, cur))

    pieces, kills, cuts = [], [], []
    cut_b, prev_ri, prev_end_src = 0.0, None, 0.0
    for ci, (ri, ks) in enumerate(clusters):
        r, last = rounds[ri], ci == len(clusters) - 1
        new_round = ri != prev_ri
        step = 4 if (new_round or last) else 2  # 换回合第一杀、全片最后一杀落在小节第 1 拍，其余落在第 1 或第 3 拍
        kb = math.ceil((cut_b + a.pre) / step - 1e-9) * step
        t = [rec(r, k) for k in ks]
        lower = 0.0 if new_round else prev_end_src
        if t[0] - (kb - cut_b) * P < lower - 1e-6:
            raise SystemExit(f"{r['dir']}：第 {ci + 1} 个镜头杀前要 {(kb - cut_b) * P:.2f} 秒画面，录像里只有 {t[0] - lower:.2f} 秒")
        if ci:
            cuts.append({"beat": cut_b, "t": round(cut_b * P, 4), "kind": "round" if new_round else "jump"})
        pieces.append({"r": ri, "a": t[0] - (kb - cut_b) * P, "b": t[0], "b0": cut_b, "b1": kb})
        ns = beats_for([y - x for x, y in zip(t, t[1:])])
        pos = kb
        kills.append({"round": ri, "tick": ks[0], "beat": pos})
        for i, n in enumerate(ns):
            pieces.append({"r": ri, "a": t[i], "b": t[i + 1], "b0": pos, "b1": pos + n})
            pos += n
            kills.append({"round": ri, "tick": ks[i + 1], "beat": pos})
        end_b = pos + a.tail if last else math.ceil(pos + a.post - 1e-9)
        avail = r["dur"] - 0.05 - t[-1]
        live = min((end_b - pos) * P, avail)
        if not last and live < (end_b - pos) * P - 1e-6:
            raise SystemExit(f"{r['dir']}：第 {ci + 1} 个镜头杀后要 {(end_b - pos) * P:.2f} 秒画面，录像里只有 {avail:.2f} 秒")
        live_b = math.floor(live / P * 2 + 1e-9) / 2  # 片尾不够放就少放，剩下的交给定格
        pieces.append({"r": ri, "a": t[-1], "b": t[-1] + live_b * P, "b0": pos, "b1": pos + live_b})
        cut_b, prev_ri, prev_end_src = pos + live_b, ri, t[-1] + live_b * P
    live_end_b = cut_b
    total_b = math.ceil((kills[-1]["beat"] + a.tail + a.hold) / 4 - 1e-9) * 4

    merged = []  # 相邻两段都是原速且源画面相接就并成一段，少一个接点
    for p in pieces:
        p["frames"] = int(round(p["b1"] * P * FPS)) - int(round(p["b0"] * P * FPS))  # 按累计位置取整，拍子不是整帧时也不会越剪越偏
        if p["frames"] <= 0:
            continue
        p["speed"] = (p["b"] - p["a"]) / (p["frames"] / FPS)
        m = merged[-1] if merged else None
        if m and m["r"] == p["r"] and abs(m["b"] - p["a"]) < 1e-6 and abs(m["speed"] - 1) < 1e-4 and abs(p["speed"] - 1) < 1e-4:
            m["b"], m["b1"], m["frames"] = p["b"], p["b1"], m["frames"] + p["frames"]
        else:
            merged.append(p)
    for k in kills:
        k["t"] = round(k["beat"] * P, 4)
        k["bar_pos"] = k["beat"] % 4 + 1  # 1 = 小节第一拍
    return {"bpm": a.bpm, "beat_sec": P, "kills": kills, "cuts": cuts, "pieces": merged,
            "live_end": round(live_end_b * P, 4), "total": round(total_b * P, 4)}


def axis_time(r, tick, a):
    """tick → 录像里的秒数，以最近的击杀锚点换算（和 direct.cut 一致）。"""
    mt, mv = min(r["segs"], key=lambda m: abs(m[0] - tick))
    return mv + (tick - mt) / a.tick_rate + a.offset


def refine(r, a):
    """击杀轴每段录像会整体偏几帧到十几帧，卡点不够准。直接在录像右上角找主角击杀条（红框）冒出来的时刻：
    红框是约 8 帧渐显的，亮背景上要更晚才看得清，所以取「渐显到一半」的时刻（插值到小数帧）再减去 --feed-lead 当作击杀时刻。
    检出了就用实测值；没检出的用同回合其他击杀的中位数。回合目录里有 kill_fix.json 的击杀用人工看图定的值。"""
    W, H, SPAN = 640, 280, 1.1
    exp = {k: axis_time(r, k, a) for k in r["kills"]}

    def onsets(k):
        a0 = max(0.0, exp[k] - SPAN)
        raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{a0:.4f}", "-t", f"{2 * SPAN:.3f}", "-i", r["src"], "-vf",
                              f"fps={FPS},{r['crop']}scale=-2:1080,crop={W}:{H}:iw-{W}:60", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                             capture_output=True).stdout
        f = np.frombuffer(raw, np.uint8)
        f = f[:len(f) // (W * H * 3) * W * H * 3].reshape(-1, H, W, 3).astype(np.int16)
        redness = f[..., 0] - (f[..., 1] + f[..., 2]) // 2
        red = (redness > 70) & (f[..., 0] > 120) & (f[..., 1] * 20 < f[..., 0] * 11)  # 绿色不到红色的 0.55：橙色、粉色的墙不算
        long = red.sum(2) > 200                      # 每帧每行：是不是一条长红线（击杀条的上下边）
        out, last = [], -99
        for j in range(24, len(long) - 20):
            if j - last < 10:
                continue
            new = (long[j + 8:j + 16].mean(0) > 0.6) & (long[j - 20:j - 14].mean(0) < 0.2) & (long[j] | long[j + 1]) & ~(long[j - 2] | long[j - 3])
            ys = np.flatnonzero(new)
            pair = [y for y in ys if any(27 <= y2 - y <= 31 for y2 in ys)]  # 上下边成对，相距约 29 行；一大片红（红墙）不算
            if not pair:
                continue
            m = np.zeros(H, bool)
            m[[y for y in ys if pair[0] - 1 <= y <= pair[0] + 3 or pair[0] + 26 <= y <= pair[0] + 33]] = True
            cols = red[j + 8:j + 16][:, m].mean((0, 1)) > 0.5
            if cols.sum() < 150:
                continue
            sig = redness[:, m][:, :, cols].mean((1, 2)).astype(float)
            base, full = np.median(sig[j - 20:j - 14]), np.median(sig[j + 8:j + 16])
            half = base + 0.5 * (full - base)
            i = next((x for x in range(j - 16, j + 8) if sig[x] >= half and sig[x + 1] >= half and sig[x + 2] >= half), None)
            if i is None or (sig[i + 1] - sig[i - 2]) / (full - base) > 0.9:  # 三帧内从无到有不是渐显（是画面切换）
                continue
            frac = i - 1 + (half - sig[i - 1]) / max(1e-6, sig[i] - sig[i - 1])
            out.append(a0 + frac / FPS - a.feed_lead)
            last = j
        return out

    cand = {k: onsets(k) for k in r["kills"]}
    pick = lambda k, bias: min(cand[k], key=lambda x: abs(x - exp[k] - bias)) - exp[k] if cand[k] else None
    d = [x for x in (pick(k, 0.0) for k in r["kills"]) if x is not None]
    if not d:
        print(f"[卡点] {os.path.basename(r['dir'])}：击杀条一个都没检出，按击杀轴剪（可能差好几帧）")
        return
    med = float(np.median(d))
    fix = {}
    if os.path.exists(os.path.join(r["dir"], "kill_fix.json")):  # 人工看图定的偏差（帧，相对击杀轴）：{"<tick>": 帧数}
        fix = {int(k): float(v) for k, v in jload(os.path.join(r["dir"], "kill_fix.json")).items()}
    r["at"], note = {}, []
    for k in r["kills"]:
        # 同一回合里隔得远的击杀偏差本来就可能不同，所以检出了就信它，不再往中位数上靠；没检出的才用中位数
        x = pick(k, 0.0)
        if k in fix:
            r["at"][k] = exp[k] + fix[k] / FPS
            note.append(f"{fix[k]:+.1f}(人工)")
        else:
            r["at"][k] = exp[k] + (x if x is not None else med)
            note.append(f"{x * FPS:+.1f}" if x is not None else f"{med * FPS:+.1f}(没检出，按中位数)")
    print(f"[卡点] {os.path.basename(r['dir'])}：画面实测的击杀时刻比击杀轴偏 {' '.join(note)} 帧")


def crop_of(src):
    """录像里画面两侧有黑边就裁掉（和 direct.cut 一样的判断）。"""
    try:
        W, H = map(int, subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "stream=width,height",
                                        "-of", "csv=p=0", src], capture_output=True, text=True).stdout.strip().split(",")[:2])
        det = subprocess.run(["ffmpeg", "-hide_banner", "-i", src, "-vf", "fps=4,cropdetect=24:2:0", "-f", "null", "-"],
                             capture_output=True, text=True, encoding="utf-8", errors="ignore").stderr
        m = re.findall(r"crop=(\d+):(\d+):(\d+):(\d+)", det)
        if m:
            w, h, x, y = map(int, m[-1])
            if W * 0.6 < w < W * 0.98:
                return f"crop={w}:{H}:{x}:0,"
    except Exception as ex:
        print("[卡点] 黑边检测失败，按原样剪：", repr(ex)[:120])
    return ""


def cut_round(out, ri, r, pieces, height):
    crop, parts, labels = r["crop"], [], ""
    for i, p in enumerate(pieces):
        n, sp = p["frames"], p["speed"]
        at, x = [], sp
        while x > 2.0:
            at.append("atempo=2.0")
            x /= 2.0
        while x < 0.5:
            at.append("atempo=0.5")
            x /= 0.5
        if abs(x - 1) > 1e-4:
            at.append(f"atempo={x:.6f}")
        end = min(r["dur"], p["b"] + 0.25)
        parts.append(f"[0:v]trim=start={p['a']:.4f}:end={end:.4f},setpts=(PTS-STARTPTS)/{sp:.6f},fps={FPS},{crop}scale=-2:{height},"
                     f"tpad=stop_mode=clone:stop_duration=0.5,trim=end_frame={n},setpts=PTS-STARTPTS[v{i}];"
                     f"[0:a]aresample={SR},atrim=start={p['a']:.4f}:end={p['b']:.4f},asetpts=PTS-STARTPTS{''.join(',' + f for f in at)},"
                     f"apad=whole_dur={n / FPS:.5f},atrim=end={n / FPS:.5f},asetpts=PTS-STARTPTS[a{i}];")
        labels += f"[v{i}][a{i}]"
    dst = os.path.join(out, f"_r{ri}.mkv")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", r["src"], "-filter_complex",
                    "".join(parts) + f"{labels}concat=n={len(pieces)}:v=1:a=1[v][a]", "-map", "[v]", "-map", "[a]",
                    "-r", str(FPS), "-c:v", "libx264", "-preset", "fast", "-crf", "15", "-c:a", "pcm_s16le", dst], check=True)
    want = sum(p["frames"] for p in pieces)
    got = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v", "-show_entries", "stream=nb_read_frames",
                          "-of", "csv=p=0", dst], capture_output=True, text=True).stdout.strip().strip(",")
    print(f"[卡点] 回合 {ri + 1}：{len(pieces)} 段，应有 {want} 帧，实际 {got} 帧")
    if got.isdigit() and int(got) != want:
        raise SystemExit(f"回合 {ri + 1} 帧数对不上，节拍会漂")
    return dst


def load_audio(p):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", p, "-ac", "2", "-ar", str(SR), "-f", "f32le", "-"], capture_output=True).stdout
    return np.frombuffer(raw, np.float32).reshape(-1, 2).copy()


def build_bgm(a, total, P):
    """成片第 0 秒对着曲子的第一拍；先放到第 loop_to 拍，之后在 loop_from~loop_to 拍之间循环。
    接点放在拍子前面一点做很短的交叉淡化，循环长度是整拍数，所以节拍网格不会漂。片尾淡出。"""
    x = load_audio(a.bgm)
    XF = int(0.05 * SR)
    a.loop_to = min(a.loop_to, int((len(x) / SR - a.first_beat) / P))  # 曲子够长就不用循环
    out = np.zeros((int(total * SR) + SR, 2), np.float32)
    ob, b0 = 0, 0
    while ob * P < total:
        s0, s1 = int(round((a.first_beat + b0 * P) * SR)), int(round((a.first_beat + a.loop_to * P) * SR))
        pre = min(XF, s0)
        c = x[s0 - pre:s1].copy()
        c[:pre] *= np.linspace(0, 1, pre)[:, None]
        c[-XF:] *= np.linspace(1, 0, XF)[:, None]
        i = int(round(ob * P * SR)) - pre
        if i < 0:
            c, i = c[-i:], 0
        seg = out[i:i + len(c)]
        seg += c[:len(seg)]
        ob += a.loop_to - b0
        b0 = a.loop_from
    out = out[:int(total * SR)]
    n = int(a.fade_beats * P * SR)
    out[-n:] *= (np.cos(np.linspace(0, np.pi, n)) * 0.5 + 0.5)[:, None]
    return out


def write_wav(p, x):
    with wave.open(p, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())


def finish(out, clips, pl, a, accent, name):
    total, live = pl["total"], pl["live_end"]
    hold = round(total - live, 4)
    fc = "".join(f"[{i}:v][{i}:a]" for i in range(len(clips))) + f"concat=n={len(clips)}:v=1:a=1[cv][ca];"
    eq = ""
    if accent:  # 击杀那一帧起一下闪白，很快退掉
        terms = [f"{a.flash}*between(t\\,{k['t']:.4f}\\,{k['t'] + a.flash_sec:.4f})*(1-(t-{k['t']:.4f})/{a.flash_sec})" for k in pl["kills"]]
        eq = f"eq=eval=frame:brightness='{'+'.join(terms)}',"
    n = len(clips)
    fc += (f"[cv]fps={FPS},{eq}tpad=stop_mode=clone:stop_duration={hold},fade=t=out:st={total - a.fade_beats * pl['beat_sec'] * 0.75:.3f}"
           f":d={a.fade_beats * pl['beat_sec'] * 0.75:.3f}[vout];"
           f"[ca]aresample={SR},volume={a.game_gain},apad=whole_dur={total}[game];[{n}:a]volume={a.bgm_gain}[bg];"
           f"[game][bg]amix=inputs=2:duration=longest:normalize=0,atrim=0:{total},loudnorm=I=-14:TP=-1.5:LRA=11,aresample={SR},"
           f"afade=t=out:st={total - 0.4:.3f}:d=0.4[aout]")
    cmd = ["ffmpeg", "-v", "error", "-y"]
    for c in clips:
        cmd += ["-i", c]
    dst = os.path.join(out, name)
    subprocess.run(cmd + ["-i", os.path.join(out, "_bgm.wav"), "-filter_complex", fc, "-map", "[vout]", "-map", "[aout]", "-t", str(total),
                          "-r", str(FPS), "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-c:a", "aac", "-b:a", "192k",
                          "-movflags", "+faststart", dst], check=True)
    print(f"[卡点] {dst}：{dur(dst):.2f}s")
    return dst


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("rounds", nargs="+")
    ap.add_argument("--bgm", required=True, help="配乐文件路径")
    ap.add_argument("--bpm", type=float, default=150.0)
    ap.add_argument("--first-beat", type=float, default=0.225, help="曲子里第一拍的秒数")
    ap.add_argument("--loop-from", type=int, default=8, help="循环段从第几拍开始（相对第一拍）")
    ap.add_argument("--loop-to", type=int, default=40, help="循环段到第几拍（超过曲子长度就用到曲子结尾）")
    ap.add_argument("--pre", type=int, default=4, help="杀前至少几拍")
    ap.add_argument("--post", type=int, default=2, help="杀后几拍")
    ap.add_argument("--tail", type=int, default=4, help="最后一杀后原速再放几拍")
    ap.add_argument("--hold", type=int, default=4, help="片尾定格渐黑至少几拍")
    ap.add_argument("--fade-beats", type=int, default=6, help="音乐淡出几拍")
    ap.add_argument("--cont", type=float, default=3.4, help="两杀真实间隔不超过这么多秒就不跳剪")
    ap.add_argument("--max-speed", type=float, default=0.08, help="连杀之间微调速的最大幅度")
    ap.add_argument("--offset", type=float, default=-0.12, help="击杀轴到录像时间的校准值（同 direct.py cut）")
    ap.add_argument("--tick-rate", type=int, default=64)
    ap.add_argument("--height", type=int, default=1080)
    ap.add_argument("--bgm-gain", type=float, default=0.8)
    ap.add_argument("--game-gain", type=float, default=0.5)
    ap.add_argument("--flash", type=float, default=0.3, help="击杀闪白的亮度")
    ap.add_argument("--flash-sec", type=float, default=0.12)
    ap.add_argument("--feed-lead", type=float, default=0.075, help="击杀条渐显到一半比击杀晚多少秒（实测约 4.5 帧）")
    ap.add_argument("--no-refine", action="store_true", help="不看画面校准，只按击杀轴剪")
    ap.add_argument("--plan-only", action="store_true", help="只排拍子，不剪")
    a = ap.parse_args()
    if not os.path.exists(a.bgm):
        raise SystemExit(f"找不到曲子 {a.bgm}（相对路径按当前目录算，要在项目根目录下跑）")
    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)
    rounds = [load_round(os.path.abspath(d)) for d in a.rounds]
    for r in rounds:
        r["crop"] = crop_of(r["src"])
        if not a.no_refine:
            refine(r, a)
    pl = plan(rounds, a)
    pl["rounds"] = [{"dir": r["dir"], "src": r["src"]} for r in rounds]
    with open(os.path.join(out, "beat_plan.json"), "w", encoding="utf-8") as f:
        json.dump(pl, f, ensure_ascii=False, indent=1)
    sp = [p["speed"] for p in pl["pieces"]]
    print(f"[卡点] {a.bpm:g} BPM，一拍 {pl['beat_sec']:.3f}s；{len(rounds)} 个回合 {len(pl['kills'])} 个击杀，{len(pl['cuts'])} 处切镜；"
          f"画面 {pl['live_end']:.2f}s，全片 {pl['total']:.2f}s；变速范围 {min(sp):.3f}~{max(sp):.3f}")
    for k in pl["kills"]:
        print(f"  击杀 回合{k['round'] + 1} tick {k['tick']}  第 {k['beat']:g} 拍 = {k['t']:.2f}s  小节内第 {k['bar_pos']:g} 拍")
    for p in pl["pieces"]:
        print(f"  段 回合{p['r'] + 1} 录像 {p['a']:.2f}~{p['b']:.2f}s → 第 {p['b0']:g}~{p['b1']:g} 拍 {p['frames']} 帧 x{p['speed']:.3f}")
    if a.plan_only:
        return
    clips = [cut_round(out, ri, r, [p for p in pl["pieces"] if p["r"] == ri], a.height) for ri, r in enumerate(rounds)]
    write_wav(os.path.join(out, "_bgm.wav"), build_bgm(a, pl["total"], pl["beat_sec"]))
    finish(out, clips, pl, a, True, "成片_卡点.mp4")
    finish(out, clips, pl, a, False, "成片_卡点_无闪白.mp4")


if __name__ == "__main__":
    main()
