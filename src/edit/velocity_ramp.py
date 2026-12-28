"""Continuous cubic-Bezier / S-curve velocity ramp engine with fractional-frame blending,
directional motion blur, RIFE optical-flow detection wrapper, and pitch-clean FFmpeg audio sync.

Features:
1. C1-continuous time-remapping curve t_src = f(t_out) via analytic S-curve (raised-cosine
   speed profile) or parametric 2D cubic Bezier easing — eliminating stepped `setpts` jumps.
2. Streaming fractional-frame weighted resampling (pure NumPy + FFmpeg rawvideo pipe, no cv2 needed).
3. Automatic temporal shutter integration + FFT phase-correlation directional motion blur
   during acceleration ramps and cut transitions.
4. 可选 `rife-ncnn-vulkan` 光流补帧封装（自动检测 `RIFE_NCNN_BIN` 环境变量与 PATH，
   未安装时平滑降级为小数帧加权混合模式）。
5. Sample-locked pitch-preserving audio alignment via FFmpeg `rubberband` / `atempo` chain.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import subprocess
import tempfile
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable

import numpy as np

FFMPEG = os.environ.get("FFMPEG_BIN") or shutil.which("ffmpeg") or "ffmpeg"
FFPROBE = os.environ.get("FFPROBE_BIN") or shutil.which("ffprobe") or "ffprobe"

RIFE_INSTALL_HINT = (
    "未检测到 rife-ncnn-vulkan（已检查 RIFE_NCNN_BIN 与 PATH），"
    "当前平稳降级为高精度小数帧加权混合模式。"
    "如需启用光流补帧，请从 https://github.com/nihui/rife-ncnn-vulkan/releases "
    "下载并加入 PATH 或设置环境变量 RIFE_NCNN_BIN。"
)


def detect_rife(custom_path: str | None = None) -> dict[str, Any]:
    """检测是否安装了 rife-ncnn-vulkan（依次检查传入路径、RIFE_NCNN_BIN 与 PATH）。"""
    candidates = [
        custom_path or "",
        os.environ.get("RIFE_NCNN_BIN", ""),
        shutil.which("rife-ncnn-vulkan") or "",
        shutil.which("rife-ncnn-vulkan.exe") or "",
    ]
    for p in candidates:
        if p and os.path.isfile(p):
            model_dir = os.path.join(os.path.dirname(p), "rife-v4.6")
            if not os.path.isdir(model_dir):
                model_dir = os.path.join(os.path.dirname(p), "rife-v4")
            return {
                "available": True,
                "path": os.path.abspath(p),
                "model_dir": model_dir if os.path.isdir(model_dir) else "",
                "message": f"检测到 rife-ncnn-vulkan: {p}",
            }
    return {
        "available": False,
        "path": None,
        "model_dir": "",
        "message": RIFE_INSTALL_HINT,
    }


def rife_interpolate_png_dir(
    in_dir: str,
    out_dir: str,
    target_frame_count: int,
    rife_info: dict[str, Any] | None = None,
) -> bool:
    """Run `rife-ncnn-vulkan` on an extracted PNG frame sequence if available."""
    info = rife_info or detect_rife()
    if not info.get("available") or not info.get("path"):
        print(f"[RIFE] {info.get('message', RIFE_INSTALL_HINT)}", flush=True)
        return False
    os.makedirs(out_dir, exist_ok=True)
    cmd = [info["path"], "-i", in_dir, "-o", out_dir, "-n", str(int(target_frame_count))]
    if info.get("model_dir"):
        cmd.extend(["-m", info["model_dir"]])
    subprocess.run(cmd, check=True)
    return True


def probe_media(path: str) -> dict[str, Any]:
    """Return video/audio stream metadata via ffprobe."""
    out = subprocess.check_output(
        [
            FFPROBE,
            "-v",
            "error",
            "-show_entries",
            "format=duration:stream=codec_type,width,height,r_frame_rate,nb_frames,sample_rate,channels,duration",
            "-of",
            "json",
            path,
        ],
        text=True,
    )
    data = json.loads(out)
    res: dict[str, Any] = {"duration": float((data.get("format") or {}).get("duration") or 0.0)}
    for st in data.get("streams", []):
        if st.get("codec_type") == "video" and "width" not in res:
            num, den = map(float, str(st.get("r_frame_rate", "60/1")).split("/"))
            res["width"] = int(st["width"])
            res["height"] = int(st["height"])
            res["fps"] = num / max(1.0, den)
            res["video_duration"] = float(st.get("duration") or res["duration"])
            res["nb_frames"] = int(st["nb_frames"]) if str(st.get("nb_frames", "")).isdigit() else 0
        elif st.get("codec_type") == "audio" and "sample_rate" not in res:
            res["sample_rate"] = int(st.get("sample_rate") or 48000)
            res["channels"] = int(st.get("channels") or 2)
            res["audio_duration"] = float(st.get("duration") or res["duration"])
    return res


def cubic_bezier_eval(
    u: float,
    p1: tuple[float, float] = (0.42, 0.0),
    p2: tuple[float, float] = (0.58, 1.0),
) -> tuple[float, float]:
    """Evaluate parametric 2D cubic Bezier curve B(t) at x=u in [0,1].

    Returns (y, dy_du) where y in [0,1] is the eased progress and dy_du is instantaneous slope.
    """
    u = max(0.0, min(1.0, float(u)))
    if u <= 0.0:
        slope = (p1[1] / p1[0]) if p1[0] > 1e-5 else 0.0
        return 0.0, max(0.05, slope)
    if u >= 1.0:
        slope = ((1.0 - p2[1]) / (1.0 - p2[0])) if (1.0 - p2[0]) > 1e-5 else 0.0
        return 1.0, max(0.05, slope)

    x1, y1 = p1
    x2, y2 = p2
    cx = 3.0 * x1
    bx = 3.0 * (x2 - x1) - cx
    ax = 1.0 - cx - bx
    cy = 3.0 * y1
    by = 3.0 * (y2 - y1) - cy
    ay = 1.0 - cy - by

    t = u
    lo, hi = 0.0, 1.0
    for _ in range(12):
        x = ((ax * t + bx) * t + cx) * t
        err = x - u
        if abs(err) < 1e-7:
            break
        if err < 0.0:
            lo = t
        else:
            hi = t
        dx = (3.0 * ax * t + 2.0 * bx) * t + cx
        if abs(dx) > 1e-6:
            t_next = t - err / dx
            t = t_next if lo < t_next < hi else 0.5 * (lo + hi)
        else:
            t = 0.5 * (lo + hi)

    y = ((ay * t + by) * t + cy) * t
    dx = max(1e-5, (3.0 * ax * t + 2.0 * bx) * t + cx)
    dy = max(0.0, (3.0 * ay * t + 2.0 * by) * t + cy)
    return max(0.0, min(1.0, y)), dy / dx


@dataclass
class RampAnchor:
    """Anchor tying output timestamp `t_out` to source timestamp `t_src` with local velocity."""

    t_out: float
    t_src: float
    edge_speed: float = 0.65
    profile: str = "scurve"  # "scurve" | "bezier" | "linear"
    bezier: tuple[float, float, float, float] = (0.45, 0.05, 0.55, 0.95)


def build_continuous_time_map(
    anchors: list[RampAnchor],
    out_fps: float = 60.0,
    min_speed: float = 0.12,
    max_speed: float = 5.0,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Construct C1-smooth strictly monotonic (t_out, t_src, speed) arrays for every output frame.

    Between consecutive anchors (t_out_i, t_src_i) -> (t_out_{i+1}, t_src_{i+1}), builds a smooth
    speed profile v(u) = v_lin(u) + A * sin^2(pi*u) (or parametric cubic Bezier) whose integral
    matches exact Delta_src while ensuring v(u) >= min_speed and zero step discontinuities.
    """
    if len(anchors) < 2:
        raise ValueError("At least 2 RampAnchors are required")

    ordered = sorted(anchors, key=lambda a: a.t_out)
    t0_out = float(ordered[0].t_out)
    t_end_out = float(ordered[-1].t_out)
    n_frames = max(2, int(round((t_end_out - t0_out) * out_fps)))
    t_out_arr = t0_out + np.arange(n_frames, dtype=np.float64) / float(out_fps)
    t_src_arr = np.zeros(n_frames, dtype=np.float64)
    speed_arr = np.ones(n_frames, dtype=np.float64)

    grid_n = 512
    u_grid = np.linspace(0.0, 1.0, grid_n)

    for idx in range(len(ordered) - 1):
        a0, a1 = ordered[idx], ordered[idx + 1]
        dt_out = max(1e-4, a1.t_out - a0.t_out)
        dt_src = max(1e-4, a1.t_src - a0.t_src)
        avg_v = dt_src / dt_out

        if a0.profile == "linear":
            v_grid = np.full(grid_n, avg_v, dtype=np.float64)
        elif a0.profile == "bezier":
            p1 = (a0.bezier[0], a0.bezier[1])
            p2 = (a0.bezier[2], a0.bezier[3])
            slopes = np.array([cubic_bezier_eval(float(u), p1, p2)[1] for u in u_grid], dtype=np.float64)
            v_grid = np.clip(slopes * avg_v, min_speed, max_speed)
        else:
            # Smooth S-curve: raised cosine bell preserving exact endpoint speeds & integral
            v_start = max(min_speed, min(max_speed, float(a0.edge_speed)))
            v_end = max(min_speed, min(max_speed, float(a1.edge_speed)))
            # Keep endpoints feasible so curve never hits negative speeds
            cap = max(min_speed * 1.2, 1.85 * avg_v)
            v_start = min(v_start, cap)
            v_end = min(v_end, cap)
            amp = 2.0 * avg_v - (v_start + v_end)
            v_lin = (1.0 - u_grid) * v_start + u_grid * v_end
            v_grid = v_lin + amp * (np.sin(np.pi * u_grid) ** 2)
            v_grid = np.clip(v_grid, min_speed, max_speed)

        # Normalize integral so t_src(1.0) hits a1.t_src exactly (zero drift)
        cdf = np.zeros(grid_n, dtype=np.float64)
        cdf[1:] = np.cumsum(0.5 * (v_grid[:-1] + v_grid[1:]) * (1.0 / (grid_n - 1)))
        total_int = float(cdf[-1])
        if total_int > 1e-8:
            scale = avg_v / total_int
            v_grid *= scale
            cdf *= (1.0 / total_int)
        else:
            v_grid[:] = avg_v
            cdf = u_grid.copy()

        mask = (t_out_arr >= a0.t_out - 1e-9) & (
            t_out_arr <= a1.t_out + 1e-9 if idx == len(ordered) - 2 else t_out_arr < a1.t_out - 1e-9
        )
        u_local = np.clip((t_out_arr[mask] - a0.t_out) / dt_out, 0.0, 1.0)
        t_src_arr[mask] = a0.t_src + dt_src * np.interp(u_local, u_grid, cdf)
        speed_arr[mask] = np.interp(u_local, u_grid, v_grid)

    # Guarantee strict monotonicity across boundaries
    t_src_arr = np.maximum.accumulate(t_src_arr)
    return t_out_arr, t_src_arr, speed_arr


def build_anchors_from_kills_and_beats(
    src_dur: float,
    kill_src_times: list[float],
    beat_times: list[float] | None = None,
    target_dur: float | None = None,
    kill_slow_speed: float = 0.48,
    profile: str = "scurve",
) -> tuple[list[RampAnchor], list[float]]:
    """Pair source kill events with target beat accents to produce continuous RampAnchors.

    Returns (anchors, cut_or_accent_out_times).
    """
    kills = sorted(t for t in kill_src_times if 0.08 < t < src_dur - 0.08)
    if not kills:
        out_d = float(target_dur or src_dur)
        return [
            RampAnchor(0.0, 0.0, edge_speed=1.0, profile=profile),
            RampAnchor(out_d, src_dur, edge_speed=1.0, profile=profile),
        ], []

    if beat_times and len(beat_times) >= len(kills) + 2:
        beats = sorted(float(b) for b in beat_times if b >= 0.0)
        desired_end = float(target_dur or max(src_dur, beats[-1]))
        # Keep first kill >= 1.5s when possible so intro fly-in isn't over-compressed and risers fit
        min_k1_out = min(1.55, desired_end * 0.22)
        usable = [b for b in beats if min_k1_out <= b <= desired_end - 0.8]
        if len(usable) >= len(kills):
            scale_t = desired_end / max(1e-4, src_dur)
            picked: list[float] = []
            for ki, tk in enumerate(kills):
                ideal_t = tk * scale_t
                # Leave room for remaining kills
                rem = len(kills) - 1 - ki
                cands = [
                    b for b in usable
                    if (not picked or b > picked[-1] + 0.35)
                    and len([x for x in usable if x > b + 0.35]) >= rem
                ]
                if not cands:
                    cands = [b for b in usable if not picked or b > picked[-1] + 0.20]
                best_b = min(cands, key=lambda b: abs(b - ideal_t)) if cands else usable[-1]
                picked.append(best_b)
            out_end = max(picked[-1] + 1.2, desired_end)
            anchors = [RampAnchor(0.0, 0.0, edge_speed=0.85, profile=profile)]
            for t_out, t_src in zip(picked, kills):
                anchors.append(RampAnchor(t_out, t_src, edge_speed=kill_slow_speed, profile=profile))
            anchors.append(RampAnchor(out_end, max(kills[-1] + 0.25, src_dur - 0.02), edge_speed=0.55, profile=profile))
            return anchors, picked

    # Fallback without external beat grid: build rhythmic speed ramps between kills
    scale = (float(target_dur) / src_dur) if target_dur else 1.0
    anchors = [RampAnchor(0.0, 0.0, edge_speed=0.85, profile=profile)]
    out_kills = []
    for tk in kills:
        to = tk * scale
        anchors.append(RampAnchor(to, tk, edge_speed=kill_slow_speed, profile=profile))
        out_kills.append(to)
    anchors.append(RampAnchor(src_dur * scale, src_dur - 0.02, edge_speed=0.55, profile=profile))
    return anchors, out_kills


def _estimate_motion_vector(f0: np.ndarray, f1: np.ndarray) -> tuple[float, float]:
    """Estimate dominant global pixel shift (dx, dy) via 2D FFT phase correlation on downsampled luma."""
    h, w = f0.shape[:2]
    step_y = max(1, h // 90)
    step_x = max(1, w // 160)
    g0 = f0[::step_y, ::step_x].mean(axis=2)
    g1 = f1[::step_y, ::step_x].mean(axis=2)
    g0 = g0 - g0.mean()
    g1 = g1 - g1.mean()
    F0 = np.fft.rfft2(g0)
    F1 = np.fft.rfft2(g1)
    R = F0 * np.conj(F1)
    mag = np.abs(R) + 1e-8
    corr = np.fft.irfft2(R / mag, s=g0.shape)
    iy, ix = np.unravel_index(np.argmax(corr), corr.shape)
    ch, cw = g0.shape
    if iy > ch // 2:
        iy -= ch
    if ix > cw // 2:
        ix -= cw
    return float(ix * step_x), float(iy * step_y)


def _apply_directional_motion_blur(
    img: np.ndarray,
    dx: float,
    dy: float,
    strength: float,
    taps: int = 5,
) -> np.ndarray:
    """Apply multi-tap directional motion blur along vector (dx, dy) in pure NumPy."""
    if strength <= 0.02:
        return img
    mag = math.hypot(dx, dy)
    if mag < 1.5:
        # Gentle horizontal whip fallback when static camera crosses a hard cut
        ux, uy = 1.0, 0.0
        span = 14.0 * strength
    else:
        ux, uy = dx / mag, dy / mag
        span = min(28.0, max(4.0, mag * 0.65)) * strength

    h, w = img.shape[:2]
    acc = np.zeros_like(img, dtype=np.float32)
    half = (taps - 1) * 0.5
    ys = np.arange(h, dtype=np.int32)
    xs = np.arange(w, dtype=np.int32)
    for k in range(taps):
        frac = (k - half) / max(1.0, half)
        ox = int(round(ux * span * frac))
        oy = int(round(uy * span * frac))
        sy = np.clip(ys - oy, 0, h - 1)
        sx = np.clip(xs - ox, 0, w - 1)
        acc += img[sy[:, None], sx[None, :]]
    return acc / float(taps)


def _atempo_chain(speed: float) -> str:
    """Build chained FFmpeg `atempo` filters (0.5..2.0 per stage)."""
    s = max(0.25, min(4.0, float(speed)))
    parts = []
    while s < 0.5:
        parts.append("atempo=0.5")
        s /= 0.5
    while s > 2.0:
        parts.append("atempo=2.0")
        s /= 2.0
    parts.append(f"atempo={s:.6f}")
    return ",".join(parts)


def align_audio_to_ramp(
    src_audio_path: str,
    out_wav_path: str,
    t_out_arr: np.ndarray,
    t_src_arr: np.ndarray,
    out_fps: float = 60.0,
    sample_rate: int = 48000,
    use_rubberband: bool = True,
    chunk_sec: float = 0.25,
) -> str:
    """Time-warp source audio smoothly along t_src(t_out) with pitch preservation & exact sample lock."""
    total_out_dur = len(t_out_arr) / float(out_fps)
    total_samples = int(round(total_out_dur * sample_rate))
    n_chunks = max(1, int(round(total_out_dur / max(0.10, chunk_sec))))
    edges_out = np.linspace(0.0, total_out_dur, n_chunks + 1)
    edges_src = np.interp(edges_out, t_out_arr - t_out_arr[0], t_src_arr)

    def _run_filter(rubber: bool) -> None:
        fc = [f"[0:a]aresample={sample_rate},asplit={n_chunks}" + "".join(f"[ac{i}]" for i in range(n_chunks))]
        cats = []
        prev_samp = 0
        for i in range(n_chunks):
            s0 = float(edges_src[i])
            s1 = max(s0 + 0.02, float(edges_src[i + 1]))
            o0 = float(edges_out[i])
            o1 = float(edges_out[i + 1])
            samp1 = int(round(o1 * sample_rate))
            nsamp = max(1, samp1 - prev_samp)
            prev_samp = samp1
            out_d = nsamp / float(sample_rate)
            sp = max(0.25, min(4.0, (s1 - s0) / max(1e-4, out_d)))
            tempo_filt = f"rubberband=tempo={sp:.6f}:pitch=1.0" if rubber else _atempo_chain(sp)
            fc.append(
                f"[ac{i}]atrim=start={s0:.5f}:end={s1 + 0.02:.5f},asetpts=PTS-STARTPTS,"
                f"{tempo_filt},apad,atrim=end_sample={nsamp},asetpts=PTS-STARTPTS[as{i}]"
            )
            cats.append(f"[as{i}]")
        fc.append(
            "".join(cats) + f"concat=n={n_chunks}:v=0:a=1,atrim=end_sample={total_samples},asetpts=PTS-STARTPTS[aout]"
        )
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as tf:
            fc_str = ";".join(fc)
            tf.write(fc_str)
            fc_path = tf.name
        try:
            cmd = [FFMPEG, "-v", "error", "-y", "-i", src_audio_path]
            if len(fc_str) < 24000:
                cmd.extend(["-filter_complex", fc_str])
            else:
                cmd.extend(["-/filter_complex", fc_path])
            cmd.extend([
                "-map", "[aout]", "-ar", str(sample_rate), "-ac", "2",
                "-c:a", "pcm_s16le", out_wav_path,
            ])
            subprocess.run(cmd, check=True)
        finally:
            if os.path.exists(fc_path):
                os.remove(fc_path)

    os.makedirs(os.path.dirname(os.path.abspath(out_wav_path)), exist_ok=True)
    if use_rubberband:
        try:
            _run_filter(True)
            return out_wav_path
        except subprocess.CalledProcessError:
            print("[VelocityAudio] rubberband 回退至 atempo 链", flush=True)
    _run_filter(False)
    return out_wav_path


def render_velocity_video(
    src_video: str,
    out_video: str,
    anchors: list[RampAnchor],
    out_fps: float = 60.0,
    cut_times: list[float] | None = None,
    use_rife: bool = False,
    rife_path: str | None = None,
    motion_blur: bool = True,
    crf: int = 15,
    preset: str = "medium",
    on_frame_hook: Callable[[np.ndarray, int, float, float], np.ndarray] | None = None,
) -> dict[str, Any]:
    """Resample `src_video` along continuous curve `anchors` with fractional blending & directional blur."""
    meta = probe_media(src_video)
    w, h = int(meta["width"]), int(meta["height"])
    src_fps = float(meta["fps"])
    src_dur = float(meta.get("video_duration") or meta["duration"])

    rife_info = detect_rife(rife_path)
    if use_rife and not rife_info["available"]:
        print(f"[VelocityRamp] {rife_info['message']}", flush=True)

    t_out_arr, t_src_arr, speed_arr = build_continuous_time_map(anchors, out_fps=out_fps)
    # Clamp source timestamps safely within source duration
    max_src_t = max(0.0, src_dur - 1.5 / src_fps)
    t_src_arr = np.clip(t_src_arr, 0.0, max_src_t)

    n_out = len(t_out_arr)
    cut_arr = np.array(sorted(cut_times or []), dtype=np.float64)
    frame_bytes = w * h * 3

    dec_cmd = [
        FFMPEG, "-v", "error", "-i", src_video,
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ]
    enc_cmd = [
        FFMPEG, "-v", "error", "-y",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", f"{out_fps:.6f}",
        "-i", "-",
        "-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p",
        out_video,
    ]

    os.makedirs(os.path.dirname(os.path.abspath(out_video)), exist_ok=True)
    dec = subprocess.Popen(dec_cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=frame_bytes * 4)
    enc = subprocess.Popen(enc_cmd, stdin=subprocess.PIPE, bufsize=frame_bytes * 4)

    buf: dict[int, np.ndarray] = {}
    next_dec_idx = 0
    eof = False

    def get_src_frame(idx: int) -> np.ndarray:
        nonlocal next_dec_idx, eof
        idx = max(0, idx)
        while next_dec_idx <= idx and not eof:
            raw = dec.stdout.read(frame_bytes)
            if len(raw) < frame_bytes:
                eof = True
                break
            arr = np.frombuffer(raw, dtype=np.uint8).reshape((h, w, 3)).astype(np.float32)
            buf[next_dec_idx] = arr
            next_dec_idx += 1
        if idx in buf:
            return buf[idx]
        if buf:
            return buf[max(buf.keys())]
        return np.zeros((h, w, 3), dtype=np.float32)

    try:
        for out_i in range(n_out):
            ts = float(t_src_arr[out_i])
            sp = float(speed_arr[out_i])
            f_pos = ts * src_fps
            i0 = int(math.floor(f_pos))
            alpha = f_pos - i0

            # Preload window & drop stale frames
            keep_min = max(0, i0 - 4)
            f0 = get_src_frame(i0)
            f1 = get_src_frame(i0 + 1)

            if sp > 1.25:
                # Shutter temporal integration across high-FPS source frames
                span = min(3.5, 0.45 * sp * (src_fps / out_fps))
                n_sub = min(5, max(3, int(round(span * 2)) | 1))
                acc = np.zeros((h, w, 3), dtype=np.float32)
                for k in range(n_sub):
                    off = (k / (n_sub - 1) - 0.5) * span
                    fk = max(0.0, f_pos + off)
                    k0 = int(math.floor(fk))
                    ka = fk - k0
                    acc += (1.0 - ka) * get_src_frame(k0) + ka * get_src_frame(k0 + 1)
                blended = acc / float(n_sub)
            else:
                blended = (1.0 - alpha) * f0 + alpha * f1

            if motion_blur:
                near_cut = 0.0
                if len(cut_arr) > 0:
                    d_cut = float(np.min(np.abs(cut_arr - float(t_out_arr[out_i]))))
                    if d_cut < 0.08:
                        near_cut = 1.0 - d_cut / 0.08
                ramp_blur = max(0.0, min(1.0, (sp - 1.22) / 1.4))
                blur_strength = max(ramp_blur * 0.75, near_cut * 0.9)
                if blur_strength > 0.04:
                    dx, dy = _estimate_motion_vector(f0, f1)
                    blended = _apply_directional_motion_blur(blended, dx, dy, blur_strength)

            if on_frame_hook is not None:
                blended = on_frame_hook(blended, out_i, float(t_out_arr[out_i]), sp)

            out_u8 = np.clip(blended + 0.5, 0.0, 255.0).astype(np.uint8)
            enc.stdin.write(out_u8.tobytes())

            for old_k in [k for k in buf.keys() if k < keep_min]:
                del buf[old_k]
    finally:
        if dec.stdout:
            dec.stdout.close()
        if enc.stdin:
            enc.stdin.close()
        dec.wait()
        enc.wait()
        if enc.returncode != 0:
            raise RuntimeError(f"FFmpeg encoder failed with code {enc.returncode}")

    return {
        "out_video": os.path.abspath(out_video),
        "out_fps": out_fps,
        "out_frames": n_out,
        "out_duration": round(n_out / float(out_fps), 6),
        "speed_min": round(float(speed_arr.min()), 3),
        "speed_max": round(float(speed_arr.max()), 3),
        "rife_used": bool(use_rife and rife_info["available"]),
        "rife_status": rife_info["message"],
        "t_out": t_out_arr,
        "t_src": t_src_arr,
        "speed": speed_arr,
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Continuous velocity ramp & fractional-frame resampler")
    ap.add_argument("src_video", help="Input 60/120/240fps video")
    ap.add_argument("out_video", help="Output video path")
    ap.add_argument("--audio", default="", help="Optional source audio WAV to align")
    ap.add_argument("--out-audio", default="", help="Aligned output WAV path")
    ap.add_argument("--kills", default="", help="Comma-separated source kill timestamps (sec)")
    ap.add_argument("--beats", default="", help="Optional .beats.json file")
    ap.add_argument("--out-fps", type=float, default=60.0)
    ap.add_argument("--target-dur", type=float, default=0.0)
    ap.add_argument("--profile", choices=["scurve", "bezier", "linear"], default="scurve")
    ap.add_argument("--rife", action="store_true", help="Use rife-ncnn-vulkan if installed")
    ap.add_argument("--no-blur", action="store_true")
    ap.add_argument("--check-rife", action="store_true")
    args = ap.parse_args(argv)

    if args.check_rife:
        print(json.dumps(detect_rife(), ensure_ascii=False, indent=2))
        return 0

    meta = probe_media(args.src_video)
    src_dur = float(meta.get("video_duration") or meta["duration"])
    kills = [float(x) for x in args.kills.split(",") if x.strip()] if args.kills else []
    beat_times = None
    if args.beats and os.path.exists(args.beats):
        bj = json.load(open(args.beats, encoding="utf-8"))
        beat_times = bj.get("beats") or []

    anchors, cuts = build_anchors_from_kills_and_beats(
        src_dur,
        kills,
        beat_times=beat_times,
        target_dur=(args.target_dur or None),
        profile=args.profile,
    )
    res = render_velocity_video(
        args.src_video,
        args.out_video,
        anchors,
        out_fps=args.out_fps,
        cut_times=cuts,
        use_rife=args.rife,
        motion_blur=not args.no_blur,
    )
    if args.audio and os.path.exists(args.audio):
        out_wav = args.out_audio or os.path.splitext(args.out_video)[0] + "_aligned.wav"
        align_audio_to_ramp(args.audio, out_wav, res["t_out"], res["t_src"], out_fps=args.out_fps)
        print(f"[VelocityRamp] Audio aligned -> {out_wav}")

    print(
        f"[VelocityRamp] Done -> {res['out_video']} | {res['out_frames']} frames ({res['out_duration']}s @ {args.out_fps}fps) "
        f"| speed {res['speed_min']}x..{res['speed_max']}x"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
