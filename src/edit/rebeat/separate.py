"""实录中的人声分离。输出保留原有相位，不生成语音、音乐或音效。"""

from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np
from scipy.fft import irfft, rfft
from scipy.ndimage import gaussian_filter
from scipy.signal import resample_poly


def stft(x, nfft, hop):
    pad = nfft // 2
    padded = np.pad(x, ((pad, pad), (0, 0)), mode="reflect")
    frames = np.lib.stride_tricks.sliding_window_view(padded, nfft, axis=0)[::hop]
    window = np.hanning(nfft + 1)[:-1].astype("f")
    return rfft(frames * window, axis=-1, workers=1)


def inverse(spec, nfft, hop):
    win = np.hanning(nfft + 1)[:-1].astype("f")
    frames = irfft(spec, axis=-1, workers=1) * win
    n = (len(frames) - 1) * hop + nfft
    out = np.zeros((n, spec.shape[1]), "f")
    weight = np.zeros(n, "f")
    for i, frm in enumerate(frames):
        sl = slice(i * hop, i * hop + nfft)
        weight[sl] += win * win
        out[sl] += frm.T
    sl = slice(nfft // 2, -(nfft // 2))
    return out[sl] / weight[sl, None]


class Extractor:
    """适配 UVR-MDX-NET-Voc_FT 的掩膜估计。仅接受已核验的本地模型。"""

    def __init__(self, path, sha256, threads=4, *, gpu=False):
        import onnxruntime as rt

        with Path(path).open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != sha256:
                raise ValueError("分离模型校验失败")
        cfg = rt.SessionOptions()
        cfg.intra_op_num_threads = threads
        cfg.inter_op_num_threads = 1
        cfg.add_session_config_entry("session.intra_op.allow_spinning", "0")
        providers = ["CPUExecutionProvider"]
        if gpu:
            if "DmlExecutionProvider" not in rt.get_available_providers():
                raise ValueError("当前环境未安装 DirectML")
            cfg.enable_mem_pattern = False
            cfg.execution_mode = rt.ExecutionMode.ORT_SEQUENTIAL
            providers = ["DmlExecutionProvider", "CPUExecutionProvider"]
        self.rt = rt.InferenceSession(str(path), cfg, providers=providers)
        if gpu and self.rt.get_providers()[0] != providers[0]:
            raise RuntimeError("DirectML 初始化未完成")
        inp = self.rt.get_inputs()[0]
        if tuple(inp.shape[1:]) != (4, 3072, 256):
            raise ValueError("模型输入格式无效")
        self.name = inp.name

    def chunk(self, x, denoise):
        z = stft(x, 7680, 1024)
        bands = z[:, :, :3072].transpose(1, 2, 0)
        mag = np.stack([bands.real, bands.imag], axis=1).reshape(1, 4, 3072, 256)
        mag[:, :, :3] = 0
        result = self.rt.run(None, {self.name: mag})[0]
        if denoise:
            result -= self.rt.run(None, {self.name: -mag})[0]
            result *= 0.5
        v = (result[0, 0::2] + 1j * result[0, 1::2]).transpose(2, 0, 1) * 1.021
        # 先验仅作为时频掩膜，输出采样全部来自输入实录。
        voice = np.abs(v)
        residue = np.abs(z[:, :, :3072] - v)
        mask = voice**2 / (voice**2 + residue**2 + 1e-10)
        mask = gaussian_filter(mask, (0.34, 0, 0.42))
        z[:, :, 3072:] = 0
        z[:, :, :3072] *= mask
        return inverse(z, 7680, 1024)

    def separate(self, x, denoise=True, overlap=0.33):
        if not (0.12 <= overlap <= 0.8):
            raise ValueError("分块重叠比例异常")
        if x.ndim != 2 or x.shape[1] != 2 or len(x) == 0 or not np.isfinite(x).all():
            raise ValueError("需要有效的双声道原录")
        wave = resample_poly(x.astype("f"), 147, 160, axis=0)
        size = 255 * 1024
        step = round(size * (1.0 - overlap))
        rim = round((size - step) / 2)
        padded = np.pad(wave, ((rim, size), (0, 0)))
        acc = np.zeros_like(padded)
        weight = np.zeros((len(padded), 1), "f")
        win = np.minimum(1, np.hanning(size).astype("f") * 2.2)[:, None]
        for i in range(0, len(wave), step):
            sl = slice(i, i + size)
            acc[sl] += self.chunk(padded[sl], denoise) * win
            weight[sl] += win
        sl = slice(rim, rim + len(wave))
        vox = resample_poly(acc[sl] / weight[sl], 160, 147, axis=0)[: len(x)]
        return vox, x - vox
