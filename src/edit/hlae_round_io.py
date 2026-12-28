"""轻量 HLAE 录制目录识别与加载工具，供 cine_impact / cine_edit / cine_parts 读取 HLAE 回合素材。"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

FFPROBE = os.environ.get("FFPROBE_BIN") or shutil.which("ffprobe") or "ffprobe"
TR = 64.0


def has_audio_stream(src: str) -> bool:
    """用 ffprobe 检测媒体文件是否包含音频流。"""
    if not src or not os.path.isfile(src):
        return False
    try:
        out = subprocess.run(
            [
                FFPROBE, "-v", "error", "-select_streams", "a:0",
                "-show_entries", "stream=codec_type", "-of", "csv=p=0", src,
            ],
            capture_output=True, text=True, check=False,
        ).stdout.strip()
        return bool(out)
    except OSError:
        return False


def is_hlae_dir(d: str) -> bool:
    """判断目录是否为 HLAE 录制回合目录（含 record_meta.json 且能定位 beauty 视频）。"""
    meta = Path(d) / "record_meta.json"
    if not meta.is_file():
        return False
    try:
        data = json.loads(meta.read_text(encoding="utf-8"))
        streams = data.get("streams") or {}
        beauty = _resolve_stream(Path(d), streams, "beauty", "beauty/video.mp4")
        return bool(beauty and os.path.isfile(beauty))
    except (OSError, ValueError, KeyError):
        return False


def _resolve_stream(base: Path, streams: dict, key: str, rel_fallback: str) -> str:
    raw = streams.get(key) or ""
    if raw and os.path.isfile(raw):
        return raw
    take_dir = streams.get("take_dir") or ""
    if take_dir:
        tail = Path(str(take_dir).replace("\\", "/")).name
        cand = base / tail / rel_fallback
        if cand.is_file():
            return str(cand)
    for cand in sorted(base.glob(f"take*/{rel_fallback}")):
        if cand.is_file():
            return str(cand)
    return ""


def _probe_duration(path: str) -> float:
    out = subprocess.run(
        [
            FFPROBE, "-v", "error", "-show_entries", "format=duration",
            "-of", "default=nw=1:nk=1", path,
        ],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    return float(out)


def load_hlae_round(d: str, *, tp_dir: str = "", feed_lead: float = 0.075, offset: float = 0.0) -> dict:
    """把 HLAE 录制目录转为 cine_impact / cine_edit 通用回合数据结构。"""
    base = Path(d).resolve()
    meta = json.loads((base / "record_meta.json").read_text(encoding="utf-8"))
    streams = meta.get("streams") or {}
    plan = meta.get("plan") or {}
    beauty = _resolve_stream(base, streams, "beauty", "beauty/video.mp4")
    audio = _resolve_stream(base, streams, "audio", "audio.wav")
    if not beauty:
        raise FileNotFoundError(f"HLAE 目录缺少 beauty 视频：{base}")
    start_tick = int(plan.get("start_tick", 0))
    tickrate = float(plan.get("tickrate") or TR)
    dur = _probe_duration(beauty)
    kills = plan.get("kills") or []
    t_kills = sorted(
        max(0.0, (int(k["tick"]) - start_tick) / tickrate + float(offset) - float(feed_lead))
        for k in kills if "tick" in k
    )
    return {
        "dir": str(base),
        "src": beauty,
        "audio_src": audio,
        "dur": dur,
        "t": t_kills,
        "tp": {},
        "kills": len(t_kills),
        "span": (t_kills[-1] - t_kills[0]) if len(t_kills) >= 2 else 0.0,
        "is_hlae": True,
        "fps": float(meta.get("fps") or plan.get("fps") or 60.0),
    }


def discover_hlae_round_info(d: str) -> dict | None:
    """为 cine_parts.find_rounds 提供 HLAE 回合摘要信息。"""
    try:
        r = load_hlae_round(d)
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError):
        return None
    if not r["t"]:
        return None
    return {
        "dir": r["dir"],
        "kills": r["kills"],
        "span": r["span"],
        "mode": "hlae",
    }


def format_chapter_title(index: int, seg: dict, chosen: list[dict]) -> tuple[str, str, str]:
    """生成分段章节的默认标题三元组 (kicker, headline, subtitle)。"""
    label = seg.get("label") or f"Part {index + 1}"
    total_kills = sum(int(r.get("kills", 0)) for r in chosen)
    kicker = f"CHAPTER {index + 1:02d}"
    headline = str(label)
    subtitle = f"{len(chosen)} 回合 · {total_kills} 击杀 · {seg.get('bpm', 0):.0f} BPM"
    return kicker, headline, subtitle
