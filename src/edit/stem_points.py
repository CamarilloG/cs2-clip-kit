"""分轨找点：用 Demucs 把歌分成 人声 / 鼓 / 贝斯 / 其他 四轨，在每一轨上各自找突出的起音，列成候选卡点。
解决的问题：整首歌混在一起时，算法分不清哪个声音是人耳觉得的「点」（比如一个人声切片）；分轨之后人声切片在人声轨里就是最突出的起音。

  python src/edit/stem_points.py <歌> [--stems vocals] [--thresh 0.2] [--from 秒 --to 秒]

需在安装了 demucs 的环境中运行。首次运行会缓存分轨结果到 --stems-dir（默认 outputs/stems），后续直接复用。
产物（在歌的旁边）：
  <歌名>.points.json        四轨各自的候选点：时刻、强度（相对该轨最强的起音）、落在第几拍（有 <歌名>.beats.json 时）
  <歌名>.<轨>.marks.json    --stems 指定的那几轨的点，格式和打点工具一样，可以在打点工具里「导入打点」后试听、删改，再交给 cine_montage.py --marks
注意：分到哪一轨是模型的判断，电子乐里的人声切片有时会被分到「其他」轨；候选点只是候选，最后还是要人耳确认。
"""
import argparse, json, os, subprocess, sys
import numpy as np

SR = 22050
STEMS = ("vocals", "drums", "bass", "other")
KIND = {"vocals": 1, "drums": 2, "other": 3, "bass": 3}   # 打点工具里的类别（颜色）


def load(p):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", p, "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"], capture_output=True).stdout
    return np.frombuffer(raw, np.float32).copy()


def separate(song, root, model, device):
    out = os.path.join(root, model, os.path.splitext(os.path.basename(song))[0])
    if not all(os.path.exists(os.path.join(out, s + ".flac")) for s in STEMS):
        print(f"[分轨] 正在用 Demucs（{model}，{device}）分轨 …", flush=True)
        subprocess.run([sys.executable, "-m", "demucs", "-n", model, "-d", device, "--flac", "-o", root, song], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return out


def onsets(x, thresh, min_gap):
    """一轨里突出的起音：能量突然变大的地方。先粗找（6 毫秒一格），再在每个点前后用细包络定到声音刚冒头的那一刻。"""
    N, H = 1024, 128
    fr = np.lib.stride_tricks.sliding_window_view(x, N)[::H] * np.hanning(N)
    e = np.sqrt((np.abs(np.fft.rfft(fr, axis=1)) ** 2).sum(1))
    d = np.convolve(np.maximum(0, np.diff(e, prepend=e[0])), np.ones(3) / 3, "same")
    if d.max() <= 0:
        return []
    t = (np.arange(len(d)) * H + N / 2) / SR
    w = max(1, int(min_gap * SR / H))
    pk = [i for i in range(w, len(d) - w) if d[i] > thresh * d.max() and d[i] == d[i - w:i + w].max()]
    k = int(0.004 * SR)
    env = np.convolve(np.abs(x), np.ones(k) / k, "same")
    out = []
    for i in pk:
        # 定到「刚升到这一下峰值 20%」的那一刻。不能取上升最陡处：人声切片内部有起伏，最陡的地方可能在开头之后几十上百毫秒
        # （实测同一个采样的四次出现，最陡处分别偏 -2、0、+105、+56 毫秒，而 20% 处是 -1、+2、+1、+3 毫秒）
        c = int(t[i] * SR)
        a, b = max(0, c - int(0.09 * SR)), min(len(env), c + int(0.15 * SR))
        base = float(env[a:max(a + 1, c - int(0.05 * SR))].min())
        peak = float(env[a:b].max())
        j = a + int(np.argmax(env[a:b] >= base + 0.2 * (peak - base)))
        out.append((round(j / SR, 3), round(float(d[i] / d.max()), 3)))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("song")
    ap.add_argument("--stems-dir", default="outputs/stems")
    ap.add_argument("--model", default="htdemucs")
    ap.add_argument("--device", default="")
    ap.add_argument("--stems", default="vocals", help="导出成打点文件的轨，逗号分隔（vocals,drums,bass,other）")
    ap.add_argument("--thresh", type=float, default=0.2, help="起音强度至少是该轨最强起音的多少才算")
    ap.add_argument("--min-gap", type=float, default=0.25, help="同一轨里两个点至少隔几秒")
    ap.add_argument("--from", dest="t0", type=float, default=0.0)
    ap.add_argument("--to", dest="t1", type=float, default=1e9)
    a = ap.parse_args()
    if not a.device:
        import torch
        a.device = "cuda" if torch.cuda.is_available() else "mps" if torch.backends.mps.is_available() else "cpu"
    d = separate(a.song, a.stems_dir, a.model, a.device)
    base = os.path.splitext(a.song)[0]
    grid = json.load(open(base + ".beats.json", encoding="utf-8")) if os.path.exists(base + ".beats.json") else None
    beat = (lambda t: round((t - grid["first_beat"]) / grid["beat_sec"], 2)) if grid else (lambda t: None)
    pts, dur = {}, 0.0
    for s in STEMS:
        x = load(os.path.join(d, s + ".flac"))
        dur = len(x) / SR
        total = float(np.sqrt(np.mean(x ** 2)))
        pts[s] = {"rms": round(total, 4), "points": [{"t": t, "strength": v, "beat": beat(t)} for t, v in onsets(x, a.thresh, a.min_gap) if a.t0 <= t <= a.t1]}
    json.dump({"file": os.path.basename(a.song), "duration": round(dur, 3), "model": a.model, "thresh": a.thresh, "stems": pts},
              open(base + ".points.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"[分轨] {os.path.basename(a.song)}：各轨候选点数 " + "，".join(f"{s} {len(pts[s]['points'])}" for s in STEMS) + f"（强度 ≥ {a.thresh}）")
    for s in [v.strip() for v in a.stems.split(",") if v.strip()]:
        marks = [{"t": p["t"], "k": KIND[s]} for p in pts[s]["points"]]
        out = f"{base}.{s}.marks.json"
        json.dump({"file": os.path.basename(a.song), "duration": round(dur, 3), "marks": marks}, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print(f"  {s} 轨 {len(marks)} 个点 → {out}")
        for p in pts[s]["points"]:
            print(f"    {p['t']:8.3f}s  强度 {p['strength']:.2f}" + (f"  第 {p['beat']:.2f} 拍（小节内第 {int(round(p['beat'] - grid.get('bar_phase', 0))) % 4 + 1} 拍附近）" if grid else ""))
    print(f"  全部候选点已存 {base}.points.json")


if __name__ == "__main__":
    main()
