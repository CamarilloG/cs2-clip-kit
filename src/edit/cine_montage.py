"""电影感卡点集锦（参考《Echoes of 2017》那类集锦电影的第一层：只靠剪辑和后期，不改录制方式）。

  .venv/Scripts/python src/edit/cine_montage.py <输出目录> <回合目录1> <回合目录2> ... [--bgm 歌] [--bpm --first-beat --music-beat --drop --end]

和 beat_montage.py 的区别（那个是「每拍硬切」）：
- 跟着一首有起伏的成品歌走：铺垫段慢动作开场，第一个击杀落在高潮进入的那一拍（--drop），最后一个击杀落在段落结束的那一拍（--end），
  中间多出来的拍数摊到各回合的开头；
- 变速：切进来先快进一小段带出环境，击杀前回到原速，击杀后放慢半拍再走；连杀之间只微调速度把间隔拉到整拍；
- 画面：30 帧输出并做帧混合（快进段混得多，自然带动态模糊）、切镜处横向甩镜模糊、宽银幕黑边、偏暖调色、暗角；
- 声音：音乐在前，游戏声只在原速和慢速段保留，快进段静音。
素材要求同 beat_montage.py：每个回合目录有 scene.json + record_result.json（录像无 HUD 只留击杀栏）。击杀时刻同样先按画面里的击杀条校准。
"""
import argparse, itertools, json, math, os, subprocess, sys
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__)))); import _paths  # noqa: E401,E402  src 各子目录进 sys.path
import beat_montage as bm

SR, FPS = 48000, 30


def accent_table(a, n_beats):
    """副歌里每半拍的重音分：这半拍的频谱（150Hz 以上，避开每拍都有的底鼓）比前半拍多出来多少。
    拍手、军鼓、合成器重击分高，只有底鼓的拍子分低。按整拍分数的 90 分位归一，封顶 1.5。键是成片里的拍号。"""
    P, N, H = 60.0 / a.bpm, 2048, 256
    x = bm.load_audio(a.bgm).mean(1)
    s0 = max(0, int((a.first_beat + (a.music_beat - 1) * P) * SR) - N)
    s1 = min(len(x), int((a.first_beat + (a.music_beat + n_beats + 1) * P) * SR) + N)
    fr = np.lib.stride_tricks.sliding_window_view(x[s0:s1], N)[::H] * np.hanning(N)
    S = np.log1p(30 * np.abs(np.fft.rfft(fr, axis=1)))[:, np.fft.rfftfreq(N, 1 / SR) > 150]
    tb = ((np.arange(len(S)) * H + s0 + N / 2) / SR - a.first_beat) / P - a.music_beat  # 每帧落在成片第几拍
    seg = lambda q0, q1: S[(tb >= q0) & (tb < q1)].mean(0) if ((tb >= q0) & (tb < q1)).any() else np.zeros(S.shape[1])
    acc = {h / 2: float(np.linalg.norm(np.maximum(0, seg(h / 2, h / 2 + 0.5) - seg(h / 2 - 0.5, h / 2)))) for h in range(0, 2 * n_beats + 1)}
    ref = np.percentile([v for q, v in acc.items() if q % 1 == 0], 90) or 1.0
    return {q: min(1.5, v / ref) for q, v in acc.items()}


def plan(rounds, a):
    P, TR = 60.0 / a.bpm, a.tick_rate
    rec = lambda r, k: r["at"][k] if k in r.get("at", {}) else bm.axis_time(r, k, a)
    acc = accent_table(a, int(max([a.end] + [float(v) for v in a.targets.split(",") if v.strip() not in ("-", "")])) + 16)
    if a.accent == "backbeat":  # 只认每小节第 2、4 拍（拍手的位置）；要求 --music-beat 落在小节第一拍上
        acc = {h / 2: (1.0 if h % 4 == 2 else 0.15 if h % 2 == 0 else 0.0) for h in range(0, 2 * len(acc))}
    marks = []
    if a.marks:  # 手动打的点（打点工具导出的 JSON：歌曲里的秒数）。只认这些点，别的拍子只给一点底分
        mk = bm.jload(a.marks)
        mk = mk.get("marks", mk) if isinstance(mk, dict) else mk
        marks = sorted(m for m in ((float(x["t"] if isinstance(x, dict) else x) - a.first_beat) / P - a.music_beat for x in mk) if m > 0)
        acc = {q: (0.1 if q % 1 == 0 else 0.0) for q in acc}
    A = lambda q: 1.0 if any(abs(q - m) < 1e-3 for m in marks) else acc.get(round(q * 2) / 2, 0.0)

    clusters = []
    for ri, r in enumerate(rounds):
        cur = [r["kills"][0]]
        for k in r["kills"][1:]:
            if (k - cur[-1]) / TR <= a.cont:
                cur.append(k)
            else:
                clusters.append({"ri": ri, "ks": cur})
                cur = [k]
        clusters.append({"ri": ri, "ks": cur})
    for ci, c in enumerate(clusters):
        r = rounds[c["ri"]]
        c["t"] = [rec(r, k) for k in c["ks"]]
        c["new_round"] = ci == 0 or clusters[ci - 1]["ri"] != c["ri"]
        c["round_last"] = ci == len(clusters) - 1 or clusters[ci + 1]["ri"] != c["ri"]
        cands = []  # 连杀里每个间隔可以拉成几拍（变速不超过 --max-speed；都不行就取最近的半拍）
        for g in [y - x for x, y in zip(c["t"], c["t"][1:])]:
            opt = [n / 2 for n in range(1, 400) if a.min_speed <= g / (n / 2 * P) <= 1 + a.max_speed]
            cands.append(opt or [max(0.5, round(g / P * 2) / 2)])
        c["cands"] = cands

    # 把击杀排到重音上：逐个镜头做动态规划，状态是「上一个镜头最后一杀在第几拍」，目标是所有击杀踩到的重音分之和最大
    # --targets：每个回合最后一杀必须落在指定的拍子上（比如歌里那个人声「呵」），前面的击杀排在它之前的重音上
    targets = [None if v.strip() in ("-", "") else float(v) for v in a.targets.split(",")] if a.targets else []  # "-" = 这个回合不指定
    if targets and len(targets) < len(rounds):
        raise SystemExit(f"--targets 给了 {len(targets)} 个点，回合有 {len(rounds)} 个")
    post_src = P * (a.post / 2 * a.slow + a.post / 2)
    best = {}
    for ci, c in enumerate(clusters):
        last, new, cache = ci == len(clusters) - 1, {}, {}
        prevs = [(None, (0.0, []))] if ci == 0 else list(best.items())
        for end_prev, (sc, chain) in prevs:
            if ci == 0:
                lo, hi = a.first_min, min(64.0 if (targets and targets[0] is not None) else a.first_max, math.floor((c["t"][0] - 0.05) / (P * max(a.intro_speed, 1e-3)) * 2) / 2)
            else:
                lower = 0.05 if c["new_round"] else clusters[ci - 1]["t"][-1] + post_src
                lead = math.floor((c["t"][0] - lower) / P * 2) / 2  # 杀前最多能铺几拍（原速也得有画面）
                lo, hi = end_prev + a.gap, min(end_prev + (64.0 if targets and c["new_round"] else a.max_gap), end_prev + a.post + lead)
            # 候选位置：半拍网格，加上落在范围内的手动打点（打点不一定在网格上）
            for kb in [lo + i * 0.5 for i in range(int(max(0.0, hi - lo) * 2 + 1e-9) + 1)] + [m for m in marks if lo - 1e-9 <= m <= hi + 1e-9]:
                inner = cache.get(kb)
                if inner is None:  # 连杀内部逐杀动态规划：从 kb 出发，每个可能的收尾拍位上最好的拍数分配
                    inner = {kb: (0.0, [])}
                    for i, opts in enumerate(c["cands"]):
                        g, nx = c["t"][i + 1] - c["t"][i], {}
                        for p0, (v0, cb) in inner.items():
                            for n in opts:
                                v1 = v0 + A(p0 + n) - a.speed_cost * abs(math.log2(max(1e-3, g / (n * P))))
                                if p0 + n not in nx or v1 > nx[p0 + n][0]:
                                    nx[p0 + n] = (v1, cb + [n])
                        inner = nx
                    cache[kb] = inner
                for pos, (v_in, combo) in inner.items():
                    val = (1.5 if ci == 0 else 1.0) * A(kb) + v_in
                    if targets and c["round_last"] and targets[c["ri"]] is not None:
                        if abs(pos - targets[c["ri"]]) > 1e-6:
                            continue
                    elif pos > a.end and not targets:
                        continue
                    if last:
                        val += A(pos)  # 最后一杀分量加倍
                    val += sc - (0 if ci == 0 else a.idle * (kb - end_prev - a.gap) ** a.idle_pow)
                    if ci and a.alt and abs((kb - end_prev) % 4) < 1e-6:
                        val -= a.alt  # 和上一杀落在小节里同一个拍位：扣分，逼着拍位换着来
                    if pos not in new or val > new[pos][0]:
                        new[pos] = (val, chain + [(kb, list(combo))])
        best = new
        if not best:
            raise SystemExit(f"排到第 {ci + 1} 个镜头（回合 {c['ri'] + 1}）时放不下了：把 --end 调大、--gap 调小，或检查 --targets 的间隔够不够放下这个回合")
    score, chain = max(best.values(), key=lambda v: v[0])
    for c, (kb, combo) in zip(clusters, chain):
        c["kb"], c["ns"] = float(kb), combo

    pieces, kills, cuts = [], [], []
    add = lambda ri, sa, sb, b0, b1, kind: pieces.append({"r": ri, "a": sa, "b": sb, "b0": b0, "b1": b1, "kind": kind})
    cut_b, prev_ri, prev_end_src = 0.0, None, 0.0
    for ci, c in enumerate(clusters):
        ri, r, t, kb, last = c["ri"], rounds[c["ri"]], c["t"], c["kb"], ci == len(clusters) - 1
        p = kb - cut_b
        lower = 0.05 if c["new_round"] else prev_end_src
        avail = t[0] - lower
        if ci == 0:  # 开场：--intro-speed 倍速带进来（0.5 是慢动作铺垫，1 是直接原速），击杀前 normal 拍回到原速
            slow_b = p - a.normal
            need = a.normal * P + slow_b * P * a.intro_speed
            if need > avail:
                raise SystemExit(f"开场要 {need:.2f} 秒画面，录像里首杀前只有 {avail:.2f} 秒；把 --drop 调小")
            add(ri, t[0] - need, t[0] - a.normal * P, 0.0, slow_b, "intro")
            add(ri, t[0] - a.normal * P, t[0], slow_b, kb, "normal")
        else:  # 切进来先快进，再过渡，再原速
            fast_b = p - a.normal - 0.25
            v = min(a.ramp, (avail / P - a.normal - 0.125) / (fast_b + 0.125)) if fast_b > 0 else 1.0
            if v < 1.0:
                raise SystemExit(f"{r['dir']}：第 {ci + 1} 个镜头杀前画面不够（只有 {avail:.2f} 秒）")
            s0 = t[0] - P * (fast_b * v + 0.25 * (v + 1) / 2 + a.normal)
            s1 = s0 + P * fast_b * v
            s2 = s1 + P * 0.25 * (v + 1) / 2
            cuts.append({"beat": cut_b, "t": round(cut_b * P, 4), "kind": "round" if c["new_round"] else "jump"})
            add(ri, s0, s1, cut_b, cut_b + fast_b, "fast")
            add(ri, s1, s2, cut_b + fast_b, cut_b + fast_b + 0.25, "ease")
            add(ri, s2, t[0], cut_b + fast_b + 0.25, kb, "normal")
        pos = kb
        kills.append({"round": ri, "tick": c["ks"][0], "beat": pos})
        for i, n in enumerate(c["ns"]):
            add(ri, t[i], t[i + 1], pos, pos + n, "between")
            pos += n
            kills.append({"round": ri, "tick": c["ks"][i + 1], "beat": pos})
        room = r["dur"] - 0.05 - t[-1]
        if last and a.part in ("first", "middle"):  # 多首歌里不是最后一段：击杀后放慢半拍，再原速放到这一段的最后一拍，紧接下一段
            h = a.post / 2
            rest = a.part_beats - pos - h
            if rest < 0 or h * P * a.slow + rest * P > room:
                raise SystemExit(f"{r['dir']}：这一段最后一杀在第 {pos:g} 拍，到段尾 {a.part_beats:g} 拍的画面不够（录像里杀后只有 {room:.2f} 秒）")
            add(ri, t[-1], t[-1] + h * P * a.slow, pos, pos + h, "slow")
            add(ri, t[-1] + h * P * a.slow, t[-1] + h * P * a.slow + rest * P, pos + h, a.part_beats, "normal")
            cut_b = a.part_beats
        elif last:  # 片尾：最后一杀后慢动作
            sb = min(a.tail, math.floor(room / (P * a.slow) * 2) / 2)
            add(ri, t[-1], t[-1] + sb * P * a.slow, pos, pos + sb, "slow")
            cut_b = pos + sb
        else:  # 击杀后放慢半拍再回原速
            h = a.post / 2
            if h * P * a.slow + h * P > room:
                raise SystemExit(f"{r['dir']}：第 {ci + 1} 个镜头杀后画面不够")
            add(ri, t[-1], t[-1] + h * P * a.slow, pos, pos + h, "slow")
            add(ri, t[-1] + h * P * a.slow, t[-1] + h * P * a.slow + h * P, pos + h, pos + a.post, "normal")
            cut_b = pos + a.post
        prev_ri, prev_end_src = ri, pieces[-1]["b"]
    total_b = a.part_beats if a.part in ("first", "middle") else math.ceil((kills[-1]["beat"] + a.tail + a.hold) / 4 - 1e-9) * 4
    fr = lambda b: int(round(b * P * FPS))
    for p_ in pieces:
        p_["frames"] = fr(p_["b1"]) - fr(p_["b0"])  # 按累计位置取整，不会越剪越偏
        p_["speed"] = (p_["b"] - p_["a"]) / (p_["frames"] / FPS) if p_["frames"] > 0 else 1.0
        if p_["frames"] > 0 and p_["speed"] < 0.25:
            p_["b"], p_["speed"] = p_["a"] + 0.25 * p_["frames"] / FPS, 0.25
    rank = sorted(v for q, v in acc.items() if q % 1 == 0)
    for k in kills:
        k["t"] = round(fr(k["beat"]) / FPS, 4)
        k["bar_pos"] = k["beat"] % 4 + 1
        k["accent"] = round(A(k["beat"]), 2)
        k["accent_pct"] = round(100 * sum(v <= A(k["beat"]) for v in rank) / len(rank))
    return {"bpm": a.bpm, "beat_sec": P, "accents": {f"{q:g}": round(v, 3) for q, v in sorted(acc.items())}, "kills": kills, "cuts": cuts, "pieces": [p_ for p_ in pieces if p_["frames"] > 0],
            "live_end": fr(cut_b) / FPS, "total": fr(total_b) / FPS}


def cut_round(out, ri, r, pieces, a):
    parts, labels = [], ""
    for i, p in enumerate(pieces):
        n, sp = p["frames"], p["speed"]
        mix = max(1, min(12, int(round(sp * 2))))  # 60 帧素材出 30 帧：原速混 2 帧，快进按倍数多混，慢动作不混
        tm = f"tmix=frames={mix}," if mix > 1 else ""
        at, x = [], sp
        while x > 2.0:
            at.append("atempo=2.0")
            x /= 2.0
        while x < 0.5:
            at.append("atempo=0.5")
            x /= 0.5
        if abs(x - 1) > 1e-4:
            at.append(f"atempo={x:.6f}")
        vol = 0.0 if sp > 1.7 else a.game_gain * (0.6 if sp < 0.75 else 1.0)
        end = min(r["dur"], p["b"] + 0.3)
        parts.append(f"[0:v]trim=start={p['a']:.4f}:end={end:.4f},{tm}setpts=(PTS-STARTPTS)/{sp:.6f},fps={FPS},{r['crop']}scale=-2:{a.height},"
                     f"tpad=stop_mode=clone:stop_duration=0.5,trim=end_frame={n},setpts=PTS-STARTPTS[v{i}];"
                     f"[0:a]aresample={SR},atrim=start={p['a']:.4f}:end={p['b']:.4f},asetpts=PTS-STARTPTS{''.join(',' + f for f in at)},"
                     f"volume={vol:.3f},apad=whole_dur={n / FPS:.5f},atrim=end={n / FPS:.5f},asetpts=PTS-STARTPTS[a{i}];")
        labels += f"[v{i}][a{i}]"
    dst = os.path.join(out, f"_r{ri}.mkv")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", r["src"], "-filter_complex",
                    "".join(parts) + f"{labels}concat=n={len(pieces)}:v=1:a=1[v][a]", "-map", "[v]", "-map", "[a]",
                    "-r", str(FPS), "-c:v", "libx264", "-preset", "fast", "-crf", "14", "-c:a", "pcm_s16le", dst], check=True)
    want = sum(p["frames"] for p in pieces)
    got = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v", "-show_entries", "stream=nb_read_frames",
                          "-of", "csv=p=0", dst], capture_output=True, text=True).stdout.strip().strip(",")
    print(f"[电影感] 回合 {ri + 1}：{len(pieces)} 段，应有 {want} 帧，实际 {got} 帧")
    if got.isdigit() and int(got) != want:
        raise SystemExit(f"回合 {ri + 1} 帧数对不上，节拍会漂")
    return dst


def build_music(a, total, P):
    x = bm.load_audio(a.bgm)
    s0 = int(round((a.first_beat + a.music_beat * P) * SR))
    seg = x[s0:s0 + int(total * SR)].copy()
    if len(seg) < int(total * SR):
        seg = np.concatenate([seg, np.zeros((int(total * SR) - len(seg), 2), np.float32)])
    n = max(1, int(a.music_fade_in * SR))
    seg[:n] *= np.linspace(0, 1, n)[:, None]
    if a.part in ("only", "last"):
        n = int(a.fade_beats * P * SR)
        seg[-n:] *= (np.cos(np.linspace(0, np.pi, n)) * 0.5 + 0.5)[:, None]
    return seg


def finish(out, clips, pl, a, name):
    total, live, P = pl["total"], pl["live_end"], pl["beat_sec"]
    hold = round(total - live, 4)
    n = len(clips)
    fc = "".join(f"[{i}:v][{i}:a]" for i in range(n)) + f"concat=n={n}:v=1:a=1[cv][ca];"
    whip = ""
    if pl["cuts"] and not a.no_whip:  # 切镜前后几帧做横向模糊，像甩镜头；两层强度，越靠近切点越糊
        near = lambda w: "+".join(f"lt(abs(t-{c['t']:.4f})\\,{w})" for c in pl["cuts"])
        whip = f"gblur=sigma=22:sigmaV=0.3:steps=2:enable='{near(0.105)}',gblur=sigma=60:sigmaV=0.3:steps=2:enable='{near(0.04)}',"
    bar = (a.height - a.scope_h) // 2
    grade = ("eq=contrast=1.10:saturation=1.14:brightness=-0.015,colorbalance=rm=0.05:gm=0.01:bm=-0.05:rh=0.04:bh=-0.04,"
             "vignette=PI/4.6," if not a.no_grade else "")
    fade = a.fade_beats * P * 0.7
    vin = f"fade=t=in:st=0:d={a.fade_in}," if a.part in ("only", "first") else ""
    vout = f",fade=t=out:st={total - fade:.3f}:d={fade:.3f}" if a.part in ("only", "last") else ""
    hold_f = f"tpad=stop_mode=clone:stop_duration={hold}," if hold > 0 else ""
    if a.part == "only":
        amaster = f"loudnorm=I=-14:TP=-1.5:LRA=11,aresample={SR},afade=t=out:st={total - 0.4:.3f}:d=0.4"
    else:
        amaster = f"alimiter=limit=0.94:level=disabled,aresample={SR}" + (f",afade=t=out:st={total - 0.4:.3f}:d=0.4" if a.part == "last" else "")
    fc += (f"[cv]fps={FPS},{whip}crop=iw:{a.scope_h}:0:{a.scope_y},{grade}pad=iw:{a.height}:0:{bar}:black,"
           f"{hold_f}{vin}null{vout}[vout];"
           f"[ca]aresample={SR},apad=whole_dur={total}[game];[{n}:a]volume={a.bgm_gain}[bg];"
           f"[game][bg]amix=inputs=2:duration=longest:normalize=0,atrim=0:{total},{amaster}[aout]")
    cmd = ["ffmpeg", "-v", "error", "-y"]
    for c in clips:
        cmd += ["-i", c]
    dst = os.path.join(out, name)
    subprocess.run(cmd + ["-i", os.path.join(out, "_bgm.wav"), "-filter_complex", fc, "-map", "[vout]", "-map", "[aout]", "-t", str(total),
                          "-r", str(FPS), "-c:v", "libx264", "-preset", "medium", "-crf", "18" if a.part == "only" else "13",
                          *(["-c:a", "aac", "-b:a", "256k", "-movflags", "+faststart"] if a.part == "only" else ["-c:a", "pcm_s16le"]), dst], check=True)
    print(f"[电影感] {dst}：{bm.dur(dst):.2f}s")
    return dst


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("rounds", nargs="+")
    ap.add_argument("--bgm", required=True, help="配乐文件路径")
    ap.add_argument("--grid", default="", help="beat_grid.py 生成的 <歌名>.beats.json；给了就用它的 bpm 和 first_beat，覆盖下面两个参数")
    ap.add_argument("--bpm", type=float, default=128.0)
    ap.add_argument("--first-beat", type=float, default=0.367, help="歌里第一拍的秒数")
    ap.add_argument("--music-beat", type=int, default=64, help="成片从歌的第几拍开始放（默认直接从副歌进）")
    ap.add_argument("--first-min", type=float, default=2, help="第一个击杀最早在成片第几拍")
    ap.add_argument("--first-max", type=float, default=8, help="第一个击杀最晚在成片第几拍")
    ap.add_argument("--end", type=float, default=71, help="最后一个击杀最晚在成片第几拍（副歌结束前）")
    ap.add_argument("--targets", default="", help="每个回合最后一杀要落在成片第几拍，逗号分隔，一个回合一个（如 15,31,47,63,79）；写 - 表示这个回合不指定")
    ap.add_argument("--gap", type=float, default=4, help="不连着的两个击杀至少隔几拍")
    ap.add_argument("--max-gap", type=float, default=8, help="不连着的两个击杀最多隔几拍")
    ap.add_argument("--idle", type=float, default=0.04, help="每多等一拍扣多少分（越大排得越紧）")
    ap.add_argument("--idle-pow", type=float, default=1.0, help="等待扣分的幂次；2 = 多出来的拍数会均匀摊到各个击杀之间")
    ap.add_argument("--part", default="only", choices=["only", "first", "middle", "last"],
                    help="多首歌的长片分段渲染：first/middle 不做片尾收尾，画面放到 --part-beats 那一拍正好结束；last 才收尾。分段的成品是高码率 mkv，交给 cine_join.py 拼")
    ap.add_argument("--part-beats", type=float, default=0, help="这一段一共几拍（--part first/middle 时必填）")
    ap.add_argument("--alt", type=float, default=0.0, help="相邻两个镜头的击杀落在小节同一拍位时扣多少分（>0 时拍位会交替）")
    ap.add_argument("--marks", default="", help="手动打点文件（打点工具导出的 JSON，歌曲里的秒数）；给了就只认这些点")
    ap.add_argument("--accent", default="auto", help="auto = 按歌里实测的重音；backbeat = 只认每小节第 2、4 拍")
    ap.add_argument("--post", type=float, default=1.5, help="击杀后留几拍（前一半慢动作）")
    ap.add_argument("--normal", type=float, default=1.5, help="击杀前原速几拍")
    ap.add_argument("--ramp", type=float, default=2.5, help="切进来那段快进的倍速上限")
    ap.add_argument("--slow", type=float, default=0.5, help="慢动作倍速（0.5 时 60 帧素材正好出 30 帧）")
    ap.add_argument("--intro-speed", type=float, default=1.0, help="开场到第一杀之前那段的倍速")
    ap.add_argument("--fade-in", type=float, default=0.25, help="开头画面渐显秒数")
    ap.add_argument("--music-fade-in", type=float, default=0.02, help="开头音乐渐入秒数；直接从副歌进就给很小的值")
    ap.add_argument("--tail", type=float, default=4, help="最后一杀后慢动作几拍")
    ap.add_argument("--hold", type=float, default=4, help="片尾定格渐黑至少几拍")
    ap.add_argument("--fade-beats", type=float, default=6)
    ap.add_argument("--cont", type=float, default=3.4, help="两杀真实间隔不超过这么多秒就不切镜")
    ap.add_argument("--max-speed", type=float, default=0.15, help="连杀之间最多加速到 1+这个值 倍")
    ap.add_argument("--min-speed", type=float, default=0.85, help="连杀之间最慢放到几倍")
    ap.add_argument("--speed-cost", type=float, default=4.0, help="连杀之间变速的代价：这个值 × |log2 倍速|，和重音分（踩中 = 1）比大小")
    ap.add_argument("--offset", type=float, default=-0.12)
    ap.add_argument("--feed-lead", type=float, default=0.075)
    ap.add_argument("--tick-rate", type=int, default=64)
    ap.add_argument("--height", type=int, default=1080)
    ap.add_argument("--scope-h", type=int, default=872, help="宽银幕画面高度（1080 里留多少）")
    ap.add_argument("--scope-y", type=int, default=84, help="从原画面第几行开始取（84 能保住右上角击杀栏）")
    ap.add_argument("--bgm-gain", type=float, default=1.0)
    ap.add_argument("--game-gain", type=float, default=0.4)
    ap.add_argument("--no-whip", action="store_true")
    ap.add_argument("--no-grade", action="store_true")
    ap.add_argument("--no-refine", action="store_true")
    ap.add_argument("--re-refine", action="store_true", help="不用回合目录里缓存的击杀时刻（kill_at.json），重新看录像校准")
    ap.add_argument("--plan-only", action="store_true")
    ap.add_argument("--name", default="成片_电影感.mp4")
    a = ap.parse_args()
    if a.grid:  # beat_grid.py（Beat This!）量出来的节拍文件：用它的速度和第一拍，并检查起点是不是小节第一拍
        g = bm.jload(a.grid)
        a.bpm, a.first_beat = float(g["bpm"]), float(g["first_beat"])
        print(f"[电影感] 节拍文件 {os.path.basename(a.grid)}：{a.bpm:g} BPM，第一拍 {a.first_beat:.3f}s，小节相位 {g.get('bar_phase')}")
        if g.get("bar_phase") is not None and (a.music_beat - int(g["bar_phase"])) % 4:
            print(f"[电影感] 注意：--music-beat {a.music_beat} 不在小节第一拍上（应为 4 的倍数加 {g['bar_phase']}），--accent backbeat 的拍位会错")
    if not os.path.exists(a.bgm):
        raise SystemExit(f"找不到歌 {a.bgm}（相对路径按当前目录算，要在项目根目录下跑）")
    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)
    rounds = [bm.load_round(os.path.abspath(d)) for d in a.rounds]
    for r in rounds:
        cache = os.path.join(r["dir"], "kill_at.json")
        if os.path.exists(cache) and not a.re_refine and not os.path.exists(os.path.join(r["dir"], "kill_fix.json")):
            c = bm.jload(cache)
            r["crop"], r["at"] = c["crop"], {int(k): v for k, v in c["at"].items()}
            continue
        r["crop"] = bm.crop_of(r["src"])
        if not a.no_refine:
            bm.refine(r, a)
            if r.get("at"):
                json.dump({"crop": r["crop"], "at": r["at"]}, open(cache, "w", encoding="utf-8"))
    pl = plan(rounds, a)
    pl["rounds"] = [{"dir": r["dir"], "src": r["src"]} for r in rounds]
    with open(os.path.join(out, "cine_plan.json"), "w", encoding="utf-8") as f:
        json.dump(pl, f, ensure_ascii=False, indent=1)
    print(f"[电影感] {a.bpm:g} BPM，一拍 {pl['beat_sec']:.4f}s；{len(rounds)} 个回合 {len(pl['kills'])} 个击杀，{len(pl['cuts'])} 处切镜；"
          f"画面 {pl['live_end']:.2f}s，全片 {pl['total']:.2f}s")
    for k in pl["kills"]:
        print(f"  击杀 回合{k['round'] + 1} 第 {k['beat']:g} 拍 = {k['t']:.2f}s  小节内第 {k['bar_pos']:g} 拍  重音分 {k['accent']:.2f}（强过 {k['accent_pct']}% 的拍子）")
    bars = int(pl["kills"][-1]["beat"]) // 4 + 2
    print("  各小节四拍的重音分：" + " | ".join(" ".join(f"{pl['accents'].get(f'{b * 4 + i:g}', 0):.1f}" for i in range(4)) for b in range(bars)))
    for p in pl["pieces"]:
        print(f"  段 回合{p['r'] + 1} {p['kind']:7s} 录像 {p['a']:.2f}~{p['b']:.2f}s → 第 {p['b0']:g}~{p['b1']:g} 拍 {p['frames']} 帧 x{p['speed']:.3f}")
    if a.plan_only:
        return
    clips = [cut_round(out, ri, r, [p for p in pl["pieces"] if p["r"] == ri], a) for ri, r in enumerate(rounds)]
    bm.write_wav(os.path.join(out, "_bgm.wav"), build_music(a, pl["total"], pl["beat_sec"]))
    finish(out, clips, pl, a, a.name)


if __name__ == "__main__":
    main()
