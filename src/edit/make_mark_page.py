"""给一首歌生成「打开就能看」的打点页面：页面里已经装好这首歌、波形、自动找出的候选点和拍子网格，用户在上面删改补，再导出。

  python3 src/edit/make_mark_page.py <歌> [--stems vocals] [--min-strength 0.2] [--from 秒 --to 秒] [--marks 现成的打点.json]

先要有 <歌名>.points.json（stem_points.py 生成）；有 <歌名>.beats.json（beat_grid.py 生成）的话页面上会画拍子网格、标出每个点在第几小节第几拍。
产物：tools/打点_<歌名>.html，和 tools/audio/<歌名>.wav（页面播放用）。
页面放的是 ffmpeg 解出来的 wav，不是原来的 m4a/mp3：浏览器解压缩格式时开头的静音处理和 ffmpeg 不一定一样，会差几十毫秒，
而剪辑脚本用的是 ffmpeg 的时间，所以页面必须放同一份解码结果，打出来的点才和成片对得上。
模板是 tools/beat_marker.html（它单独打开时是通用版：自己拖音频进去）。
"""
import argparse, base64, json, os, subprocess, urllib.parse
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(os.path.dirname(os.path.dirname(HERE)), "tools")
SR, BPS = 22000, 500          # 22000 / 500 = 每格正好 44 个采样（2 毫秒）
KIND = {"vocals": 1, "drums": 2, "other": 3, "bass": 3}
CN = {"vocals": "人声轨", "drums": "鼓轨", "other": "其他轨", "bass": "贝斯轨"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("song")
    ap.add_argument("--stems", default="vocals", help="把哪几轨的候选点放进页面，逗号分隔")
    ap.add_argument("--min-strength", type=float, default=0.2)
    ap.add_argument("--from", dest="t0", type=float, default=0.0)
    ap.add_argument("--to", dest="t1", type=float, default=1e9)
    ap.add_argument("--marks", default="", help="不用 points.json，直接放这个打点文件里的点")
    a = ap.parse_args()
    base, name = os.path.splitext(a.song)[0], os.path.splitext(os.path.basename(a.song))[0]
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", a.song, "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"], capture_output=True).stdout
    x = np.frombuffer(raw, np.float32)
    n = len(x) // (SR // BPS)
    b = x[:n * (SR // BPS)].reshape(n, -1)
    mn, mx, en = b.min(1), b.max(1), np.abs(b).mean(1)
    on = np.zeros(n)                # 起音曲线，和页面里现算的那版同一个公式：后 8 毫秒的响度比前 8 毫秒多出来多少
    on[4:n - 4] = np.maximum(0, sum(en[4 + i:n - 4 + i] for i in range(4)) - sum(en[4 - i:n - 4 - i] for i in range(1, 5)))
    enc = lambda v, t: base64.b64encode(v.astype(t).tobytes()).decode()
    # 很响的歌解码后峰值会超过满幅（实测有到 1.69 的），直接存 16 位 wav 会被削平、听着失真；量出峰值，降到 -1 dB 以内再存
    st = np.frombuffer(subprocess.run(["ffmpeg", "-v", "error", "-i", a.song, "-ac", "2", "-ar", "44100", "-f", "f32le", "-"], capture_output=True).stdout, np.float32)
    peak = float(np.abs(st).max()) or 1.0
    gain = min(1.0, 0.89 / peak)
    scale = 1.0 / max(1e-6, float(max(-mn.min(), mx.max())))   # 波形图按这首歌自己的峰值撑满
    os.makedirs(os.path.join(TOOLS, "audio"), exist_ok=True)
    wav = os.path.join(TOOLS, "audio", name + ".wav")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", a.song, "-ac", "2", "-ar", "44100", "-af", f"volume={gain:.4f}", "-c:a", "pcm_s16le", wav], check=True)
    if a.marks:
        mk = json.load(open(a.marks, encoding="utf-8"))
        marks = [{"t": float(m["t"]), "k": int(m.get("k", 1))} for m in (mk.get("marks", mk) if isinstance(mk, dict) else mk)]
        note = "来自 " + os.path.basename(a.marks)
    else:
        pts = json.load(open(base + ".points.json", encoding="utf-8"))["stems"]
        stems = [s.strip() for s in a.stems.split(",") if s.strip()]
        marks = [{"t": p["t"], "k": KIND[s]} for s in stems for p in pts[s]["points"] if p["strength"] >= a.min_strength]
        note = "、".join(f"{CN[s]}（类别 {KIND[s]}）" for s in stems) + "上突出的起音"
    marks = sorted((m for m in marks if a.t0 <= m["t"] <= a.t1), key=lambda m: m["t"])
    grid = None
    if os.path.exists(base + ".beats.json"):
        g = json.load(open(base + ".beats.json", encoding="utf-8"))
        grid = {"first": g["first_beat"], "beat": g["beat_sec"], "bar": g.get("bar_phase", 0), "bpm": g["bpm"]}
    data = {"name": os.path.basename(a.song), "duration": round(len(x) / SR, 3), "audio": "audio/" + urllib.parse.quote(name + ".wav"),
            "marks": marks, "note": note, "grid": grid,
            "mn": enc(np.clip(mn * scale * 127, -127, 127), np.int8), "mx": enc(np.clip(mx * scale * 127, -127, 127), np.int8),
            "onset": enc(np.clip(on / (on.max() or 1) * 255, 0, 255), np.uint8)}
    html = open(os.path.join(TOOLS, "beat_marker.html"), encoding="utf-8").read()
    assert html.count("<!--PRELOAD-->") == 1
    html = html.replace("<!--PRELOAD-->", "<script>window.PRELOAD = " + json.dumps(data, ensure_ascii=False) + ";</script>")
    html = html.replace("<title>音乐打点工具</title>", f"<title>打点 · {name}</title>")
    out = os.path.join(TOOLS, f"打点_{name}.html")
    open(out, "w", encoding="utf-8").write(html)
    print(f"[打点页面] {out}：{len(marks)} 个自动点（{note}）" + (f"，网格 {grid['bpm']:g} BPM" if grid else "，没有拍子网格") +
          f"；页面 {os.path.getsize(out) / 1e6:.1f} MB，音频 {os.path.getsize(wav) / 1e6:.0f} MB；原始峰值 {peak:.2f}，播放音量 x{gain:.2f}")
    return out


if __name__ == "__main__":
    main()
