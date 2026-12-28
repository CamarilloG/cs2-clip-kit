"""只处理实录。把合轨解说较多的中频压低，原录瞬态、左右声道与采样时间保留。"""
from __future__ import annotations

from pathlib import Path
import numpy as np
from scipy.ndimage import gaussian_filter1d, maximum_filter1d
from scipy.signal import butter, sosfilt


def isolate(data):
    """输入与输出均为立体声 48 kHz PCM。单声道转播不宜用左右相减。"""
    grain = 48
    x = data.astype(np.float32, copy=False)
    if x.ndim != 2 or x.shape[1] != 2 or len(x) < grain:
        raise ValueError("场馆声需要双声道 PCM")
    size = len(x)//grain
    power = np.sqrt(np.mean(x[:size*grain].reshape(size, grain*2)**2, axis=1))
    base = gaussian_filter1d(power, 69)
    rise = gaussian_filter1d(power, 1.6)
    lead = np.roll(rise, 9)
    lead[:9] = rise[:9]
    flux = (rise-lead)/np.maximum(.013,base)
    active = np.clip((flux-.42)*.8,0,1)
    accents = gaussian_filter1d(maximum_filter1d(active, 33, origin=11), 5)
    mid = butter(2,[126,4400],fs=48000,btype="band",output="sos").astype("f")
    # 正反向各一次，抑制相位偏移。
    vocal = sosfilt(mid,sosfilt(mid,x,axis=0)[::-1],axis=0)[::-1]
    env = np.repeat(accents,grain)
    if len(env)<len(x):
        env = np.pad(env,(0,len(x)-len(env)),mode="edge")
    dry = x - vocal*.975
    dry += (.104*env)[:,None]*vocal
    return dry*(.157+.843*env)[:,None]


def room_decoder(decode, edit):
    """按剪辑表明确选择转播声，不处理外加乐曲或原速解说。"""
    files = {Path(edit.sources[k].audio) for k in edit.data.get("venue", [])}
    def read(path, *args, **kwargs):
        pcm = decode(path,*args,**kwargs)
        return isolate(pcm) if Path(path) in files else pcm
    return read
