"""src 各能力子目录共用的路径引导：把子目录加入 sys.path，模块之间按原模块名互相 import。"""
from __future__ import annotations

import os
import sys

SRC = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(SRC)
SUBS = ("demo", "director", "record", "edit")

for _d in (SRC, *(os.path.join(SRC, s) for s in SUBS)):
    if _d not in sys.path:
        sys.path.insert(0, _d)


def script(name: str) -> str:
    """按文件名找 src 子目录下的脚本路径（供跨目录起子进程用）。"""
    for s in SUBS:
        p = os.path.join(SRC, s, name)
        if os.path.exists(p):
            return p
    raise FileNotFoundError(f"src 子目录下找不到脚本：{name}")
