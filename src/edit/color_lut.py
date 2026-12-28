"""轻量 3D 色彩查找表（LUT）生成器，供原色高光可选调色预设与盲选对照使用。"""
from __future__ import annotations

import numpy as np

_LUT_CACHE: dict[tuple[str, int], np.ndarray] = {}


def _apply_scurve(x: np.ndarray, strength: float) -> np.ndarray:
    s = x * x * (3.0 - 2.0 * x)
    return x + (s - x) * strength


def _apply_saturation(x: np.ndarray, factor: float) -> np.ndarray:
    luma = (0.2126 * x[..., 0] + 0.7152 * x[..., 1] + 0.0722 * x[..., 2])[..., None]
    return luma + (x - luma) * factor


def _transform_lut_colors(rgb: np.ndarray, preset: str) -> np.ndarray:
    x = np.clip(rgb, 0.0, 1.0).astype(np.float32)
    luma = (0.2126 * x[..., 0] + 0.7152 * x[..., 1] + 0.0722 * x[..., 2])[..., None]

    if preset == "cool-film":
        x = 0.024 + x * 0.945
        x = _apply_scurve(x, 0.34)
        x = _apply_saturation(x, 0.92)
        sh = (1.0 - luma) ** 1.6
        hi = luma ** 1.8
        x = x + sh * np.array([-0.015, 0.020, 0.065], dtype=np.float32)
        x = x - hi * np.array([0.018, 0.006, -0.012], dtype=np.float32)
        return np.clip(x, 0.0, 1.0)

    if preset == "vivid":
        x = _apply_scurve(x, 0.32)
        sat_boost = 1.34 - 0.16 * np.max(x, axis=-1, keepdims=True)
        x = luma + (x - luma) * sat_boost
        return np.clip(x * 1.03 - 0.012, 0.0, 1.0)

    if preset == "warm-bloom":
        x = _apply_scurve(x, 0.28)
        x = _apply_saturation(x, 1.24)
        shadow_w = (1.0 - luma) ** 1.4
        high_w = luma ** 1.15
        x = x + shadow_w * np.array([0.045, 0.022, -0.015], dtype=np.float32)
        x = x + high_w * np.array([0.085, 0.045, -0.040], dtype=np.float32)
        return np.clip(x * np.array([1.04, 1.01, 0.94], dtype=np.float32), 0.0, 1.0)

    if preset == "noir":
        mono = np.repeat(luma, 3, axis=-1)
        mono = _apply_scurve(mono, 0.58)
        mono = 0.030 + mono * 0.95
        tint = (1.0 - luma) * np.array([0.0, 0.008, 0.022], dtype=np.float32)
        return np.clip(mono + tint, 0.0, 1.0)

    return x


def build_3d_lut(preset: str, size: int = 33) -> np.ndarray:
    """生成或复用 ``(size, size, size, 3)`` float32 3D LUT。"""
    key = (preset, size)
    if key in _LUT_CACHE:
        return _LUT_CACHE[key]
    axis = np.linspace(0.0, 1.0, size, dtype=np.float32)
    bb, gg, rr = np.meshgrid(axis, axis, axis, indexing="ij")
    grid = np.stack([rr, gg, bb], axis=-1)
    lut = _transform_lut_colors(grid, preset).astype(np.float32)
    _LUT_CACHE[key] = lut
    return lut
