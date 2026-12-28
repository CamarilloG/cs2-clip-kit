"""量一首歌的节拍网格：用 Beat This!（CPJKU，ISMIR 2024）检出每一拍和每小节第一拍，再拟合成恒定速度的网格。
给 cine_montage.py / beat_montage.py 的 --bpm、--first-beat、--music-beat 用。

  .venv-mir/bin/python src/edit/beat_grid.py <歌> [--device mps|cpu|cuda] [--out <json>]

要在装了 beat-this 的环境里跑（Mac 上是项目里的 .venv-mir；第一次会下载约 80MB 的模型）。
结果存到 <歌名>.beats.json：逐拍时刻、强拍时刻、拟合出的 bpm / first_beat、小节相位，以及哪些段落模型没检出拍子。
注意：模型给的是「拍子在哪」，分辨率 20 毫秒；first_beat 是整体拟合值，具体某个声音（拍手、人声切片）的起音可能比网格早或晚几十毫秒，
要对某个声音卡点时还得量那个声音自己的起音（或用打点工具）。
"""
import argparse, json, os, subprocess, sys
import numpy as np

SR = 22050


def load(path):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"], capture_output=True).stdout
    return np.frombuffer(raw, np.float32).copy()


def fit_grid(beats):
    """把逐拍时刻拟合成 t = first + k * P。
    模型的时间分辨率是 20 毫秒，相邻间隔会被量化（128 BPM 会量成 0.46 或 0.48），而且有的段落模型会按双倍速度标拍，
    所以不能直接拿间隔的中位数当拍长。做法：每 40 拍局部回归一次拍长，取中位数当初值（少数段落标错不影响）；
    在初值 ±1.5% 里细搜，找让最多拍子落在网格 30 毫秒内的拍长和相位；最后用落在网格上的拍子做一次线性回归。"""
    d = np.diff(beats)
    loc = []
    for i in range(0, max(1, len(beats) - 40), 20):
        seg = beats[i:i + 40]
        k = np.concatenate([[0], np.cumsum(np.maximum(1, np.round(np.diff(seg) / np.median(d))))])
        loc.append(np.polyfit(k, seg, 1)[0])
    P0 = float(np.median(loc))
    best = (-1, P0, 0.0)
    for P in np.linspace(P0 * 0.985, P0 * 1.015, 1501):
        ph = beats % P
        t0 = float(np.angle(np.mean(np.exp(2j * np.pi * ph / P))) / (2 * np.pi) * P) % P   # 相位取圆周平均
        n = int((np.abs((beats - t0 + P / 2) % P - P / 2) < 0.03).sum())
        if n > best[0]:
            best = (n, float(P), t0)
    _, P, t0 = best
    for _ in range(2):
        k = np.round((beats - t0) / P)
        ok = np.abs(beats - (t0 + k * P)) < 0.04
        A = np.vstack([np.ones(ok.sum()), k[ok]]).T
        (t0, P), *_ = np.linalg.lstsq(A, beats[ok], rcond=None)
    k = np.round((beats - t0) / P)
    res = beats - (t0 + k * P)
    first = t0 - np.floor(t0 / P) * P          # 折到第一个不小于 0 的拍子
    return float(P), float(first), res, np.round((beats - first) / P).astype(int)


def onset_offset(x, P, first):
    """模型标的拍点通常比鼓点的起音晚一点（实测约 30 毫秒）。量一下：全频谱的起音峰离模型网格差多少，取中位数。"""
    N, H = 1024, 64
    fr = np.lib.stride_tricks.sliding_window_view(x, N)[::H] * np.hanning(N)
    e = np.log1p(50 * np.abs(np.fft.rfft(fr, axis=1))).sum(1)
    d = np.convolve(np.maximum(0, np.diff(e)), np.ones(3) / 3, "same")
    t = (np.arange(len(d)) + 1) * H / SR + N / 2 / SR
    thr, w = np.percentile(d, 90), 20
    pk = np.array([t[i] for i in range(w, len(d) - w) if d[i] > thr and d[i] == d[i - w:i + w].max()])
    off = (pk - first + P / 2) % P - P / 2
    near = off[np.abs(off) < 0.08]
    return (float(np.median(near)), int(len(near))) if len(near) >= 20 else (0.0, int(len(near)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("path")
    ap.add_argument("--device", default="")
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    import torch
    from beat_this.inference import Audio2Beats
    dev = a.device or ("cuda" if torch.cuda.is_available() else "mps" if torch.backends.mps.is_available() else "cpu")
    x = load(a.path)
    try:
        beats, downs = Audio2Beats(checkpoint_path="final0", device=dev, dbn=False)(x, SR)
    except Exception as ex:
        if dev == "cpu":
            raise
        print(f"[节拍] {dev} 上跑不了（{repr(ex)[:100]}），改用 cpu")
        dev = "cpu"
        beats, downs = Audio2Beats(checkpoint_path="final0", device=dev, dbn=False)(x, SR)
    beats, downs = np.asarray(beats, float), np.asarray(downs, float)
    P, first, res, idx = fit_grid(beats)
    ok = np.abs(res) < 0.06
    off, n_on = onset_offset(x, P, first)
    first_onset = first + off
    # 小节相位：强拍落在网格的第几号拍上（对 4 取余，票数最多的那个）
    didx = np.round((downs - first) / P).astype(int)
    votes = np.bincount(didx % 4, minlength=4)
    bar = int(votes.argmax())
    # 没检出拍子的段落：网格上连续 4 拍以上没有对应的检出拍
    dur, have = len(x) / SR, set(idx[ok].tolist())
    gaps, run = [], []
    for k in range(int((dur - first) / P)):
        if k in have:
            if len(run) >= 4:
                gaps.append((run[0], run[-1]))
            run = []
        else:
            run.append(k)
    if len(run) >= 4:
        gaps.append((run[0], run[-1]))
    out = a.out or os.path.splitext(a.path)[0] + ".beats.json"
    json.dump({"file": os.path.basename(a.path), "duration": round(dur, 3), "model": "beat_this final0", "device": dev,
               "bpm": round(60 / P, 4), "beat_sec": round(P, 6), "first_beat": round(first_onset, 4), "first_beat_model": round(first, 4), "onset_offset_ms": round(off * 1000, 1), "bar_phase": bar,
               "residual_ms": {"median_abs": round(float(np.median(np.abs(res[ok]))) * 1000, 1), "p95_abs": round(float(np.percentile(np.abs(res[ok]), 95)) * 1000, 1)},
               "off_grid_beats": int((~ok).sum()), "no_beat_ranges": [[int(s), int(e)] for s, e in gaps],
               "beats": [round(float(t), 3) for t in beats], "downbeats": [round(float(t), 3) for t in downs]},
              open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"[节拍] {os.path.basename(a.path)}：{dur:.1f} 秒，检出 {len(beats)} 拍、{len(downs)} 个强拍（{dev}）")
    print(f"  速度 {60 / P:.3f} BPM（一拍 {P:.5f}s）；第一拍 {first:.3f}s；检出的拍子离网格的偏差：中位 {np.median(np.abs(res[ok])) * 1000:.1f} ms，95% 在 {np.percentile(np.abs(res[ok]), 95) * 1000:.1f} ms 内；"
          f"不在网格上的 {int((~ok).sum())} 拍")
    print(f"  起音校准：拍点附近 {n_on} 个起音峰比模型网格偏 {off * 1000:+.1f} ms → 卡点用的第一拍 --first-beat {first_onset:.3f}（模型原值 {first:.3f}）")
    print(f"  小节相位：强拍落在网格拍号 ≡ {bar} (mod 4) 上（四个相位的票数 {votes.tolist()}）→ --music-beat 取 4 的倍数加 {bar} 时落在小节第一拍")
    print("  没检出拍子的段落（网格拍号）：" + ("、".join(f"{s}~{e}（{first + s * P:.1f}~{first + (e + 1) * P:.1f}s）" for s, e in gaps) or "无"))
    print(f"  已存 {out}")


if __name__ == "__main__":
    main()
