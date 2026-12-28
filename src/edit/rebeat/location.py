"""仅从所选实录保留两路信号中相干的环境声。对照音轨只提供相关系数。"""

from __future__ import annotations

import numpy as np
from scipy import signal
from scipy.ndimage import gaussian_filter as smooth

SR = 48000


def refine(studio, witness, radius=3200):
    """只校正小于 radius 个采样的残余误差，返回参考信号相对所选实录的延迟。"""
    if studio.shape != witness.shape or studio.ndim != 1 or len(studio) <= 2 * radius:
        raise ValueError("需提供两段已粗对齐、等长的单声道收音")
    x, y = [np.diff(t) for t in (studio, witness)]
    cc = signal.correlate(y, x, method="fft", mode="full")
    cc = cc[len(x) - 1 - radius : len(x) + radius]
    idx = int(abs(cc).argmax())
    norm = max(1e-8, np.linalg.norm(x) * np.linalg.norm(y))
    return idx - radius, float(cc[idx] / norm)


def direct(sound, ref, vox=None):
    """相位和能量均以 sound 为来源。ref 不参与合轨。"""
    if sound.ndim != 1 or len(sound) < 2048 or sound.shape != ref.shape:
        raise ValueError("两段环境声的采样数不匹配")
    args = {"fs": SR, "nperseg": 1536, "noverlap": 1152}
    transform = lambda s: signal.stft(s, **args)[2]
    a, b = transform(sound), transform(ref)

    # 约 20 毫秒局部一致性。对于复合节目，保留跨录音相干的同场瞬态。
    def power(z):
        return smooth(z, (2.2, 2.4), mode="nearest")

    aa = power(abs(a) ** 2)
    bb = power(abs(b) ** 2)
    cross = power(a * b.conj())
    denom = np.sqrt(aa * bb) + 1e-12
    coh = np.maximum(0, 0.78 * cross.real + 0.22 * np.abs(cross)) / denom
    filt = np.clip((coh - 0.26) / 0.56, 0, 1)
    ratio = np.sqrt(bb / (aa + 1e-10))
    confidence = filt * np.minimum(1, ratio * 2.7)
    if vox is not None:
        if vox.shape != sound.shape:
            raise ValueError("分离人声长度异常")
        vv = abs(transform(vox))
        confidence *= np.maximum(
            0.035, np.minimum(1, np.abs(a) / (vv + 0.00001) - 0.93) ** 1.0
        )
    gain = smooth(confidence.astype("f"), (0.85, 0.6))
    return signal.istft(a * gain, **args)[1][: len(sound)].astype("f")
