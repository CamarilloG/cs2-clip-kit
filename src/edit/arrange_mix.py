"""把几首歌的段落按乐句边界接成一条配乐（多首歌的长集锦用），并写出编排文件给后面分段剪辑用。

  python3 src/edit/arrange_mix.py <编排.json> <输出目录>

编排.json：{"name": "mix_v1", "outro_beats": 8, "segments": [{"song": "path/to/song.flac", "from_beat": 16, "beats": 80, "label": "…"}, …]}
每首歌旁边要有 beat_grid.py 生成的 .beats.json；from_beat 是那首歌网格上的拍号（取 16 的倍数加小节相位，段落才从乐句开头起）。
接点放在拍子前 30 毫秒做交叉淡化；各段先拉到相同响度（-14 LUFS）再接，免得换歌时忽大忽小。最后一段后面多留 outro_beats 拍并淡出。
产物：<输出目录>/<name>.flac 和 <name>.json（每段在成品里的起止秒数、速度、第一拍位置）。
"""
import json, os, subprocess, sys, wave
import numpy as np

SR = 48000


def load(p):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", p, "-ac", "2", "-ar", str(SR), "-f", "f32le", "-"], capture_output=True).stdout
    return np.frombuffer(raw, np.float32).reshape(-1, 2).copy()


def lufs(x):
    p = subprocess.run(["ffmpeg", "-hide_banner", "-f", "f32le", "-ar", str(SR), "-ac", "2", "-i", "-", "-af", "ebur128", "-f", "null", "-"],
                       input=x.astype(np.float32).tobytes(), capture_output=True)
    return float(p.stderr.decode("utf-8", "ignore").split("Integrated loudness:")[-1].split("I:")[1].split("LUFS")[0])


def main():
    arr, out = json.load(open(sys.argv[1], encoding="utf-8")), sys.argv[2]
    os.makedirs(out, exist_ok=True)
    XF, parts, meta, segmeta, t = int(0.03 * SR), [], [], [], 0.0
    segs = arr["segments"]
    for i, s in enumerate(segs):
        g = json.load(open(os.path.splitext(s["song"])[0] + ".beats.json", encoding="utf-8"))
        P, f0 = g["beat_sec"], g["first_beat"]
        x = load(s["song"])
        n = s["beats"] + (arr.get("outro_beats", 8) if i == len(segs) - 1 else 0)
        a, b = int(round((f0 + s["from_beat"] * P) * SR)), int(round((f0 + (s["from_beat"] + n) * P) * SR))
        pre = min(XF, a) if i else 0
        seg = x[a - pre:b].copy()
        gain = 10 ** ((-14.0 - lufs(seg[pre:pre + int(s["beats"] * P * SR)])) / 20)
        seg *= gain
        parts.append((seg, pre))
        first = True
        for nb in s.get("parts") or [s["beats"]]:   # parts：同一首歌连续放，只是给剪辑分成几段来排（音频上不切、不改响度）
            meta.append({"song": s["song"], "label": s.get("label", ""), "bpm": g["bpm"], "beat_sec": P, "from_beat": s["from_beat"], "beats": nb,
                         "bar_phase": g.get("bar_phase", 0), "start": round(t, 4), "end": round(t + nb * P, 4), "gain_db": round(20 * np.log10(gain), 1)})
            segmeta.append(meta[-1] if first else None)
            first = False
            t += nb * P
        assert sum(s.get("parts") or [s["beats"]]) == s["beats"], "parts 加起来要等于 beats"
    total = t + arr.get("outro_beats", 8) * meta[-1]["beat_sec"]
    mix = np.zeros((int(total * SR) + SR, 2), np.float32)
    for (seg, pre), m in zip(parts, [m for m in segmeta if m]):
        i0 = int(round(m["start"] * SR)) - pre
        if pre:  # 交叉淡化：上一段的结尾淡出，这一段的预卷淡入
            w = np.linspace(0, 1, pre)[:, None]
            mix[i0:i0 + pre] *= np.cos(w * np.pi / 2)
            seg[:pre] *= np.sin(w * np.pi / 2)
        mix[i0:i0 + len(seg)] = (mix[i0:i0 + len(seg)] if pre else 0) + 0  # 占位，下面叠加
        mix[i0:i0 + pre] += seg[:pre]
        mix[i0 + pre:i0 + len(seg)] = seg[pre:]
    mix = mix[:int(total * SR)]
    n = int(arr.get("outro_beats", 8) * meta[-1]["beat_sec"] * SR)
    if n and arr.get("outro_fade", True):   # outro_fade=false：歌本身就在这里结束，不再人为淡出
        mix[-n:] *= (np.cos(np.linspace(0, np.pi, n)) * 0.5 + 0.5)[:, None]
    peak = float(np.abs(mix).max())
    if peak > 0.98:
        mix *= 0.98 / peak
    wav = os.path.join(out, arr["name"] + ".wav")
    with wave.open(wav, "wb") as w:
        w.setnchannels(2); w.setsampwidth(3); w.setframerate(SR)
        w.writeframes((np.clip(mix, -1, 1) * 8388607).astype("<i4").astype("<u4").view(np.uint8).reshape(-1, 4)[:, :3].tobytes())
    flac = os.path.join(out, arr["name"] + ".flac")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", wav, "-c:a", "flac", flac], check=True)
    os.remove(wav)
    json.dump({"name": arr["name"], "file": os.path.basename(flac), "duration": round(total, 3), "peak_scale": round(min(1.0, 0.98 / peak), 3), "segments": meta},
              open(os.path.join(out, arr["name"] + ".json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"[配乐] {flac}：{total:.1f} 秒，{len(meta)} 段")
    for m in meta:
        print(f"  {m['start']:6.1f}~{m['end']:6.1f}s  {m['bpm']:.0f} BPM  {m['beats']} 拍  响度调整 {m['gain_db']:+.1f} dB  {m['label']}")


if __name__ == "__main__":
    main()
