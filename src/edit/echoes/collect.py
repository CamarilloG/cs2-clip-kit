"""建立独立本地重剪目录。只复制实际使用的原录，配乐保留本版等长的无损剪辑轨。"""
from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import shutil

from scipy.io import wavfile

if __package__:
    from . import sound
    from .timeline import Edit, FPS, SR
else:
    import sound
    from timeline import Edit, FPS, SR


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def copy_file(src, dst):
    dst.parent.mkdir(parents=True, exist_ok=True)
    with src.open("rb") as a, dst.open("xb") as b:
        shutil.copyfileobj(a, b, 2**20)
    expected = digest(src)
    if expected != digest(dst):
        raise OSError(f"素材复制不完整 {dst}")
    return expected


def save(dst, data):
    with dst.open("x", encoding="utf8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def collect(edit, folder):
    if folder.exists():
        raise FileExistsError(f"保留已有目录 {folder}")
    data = deepcopy(edit.data)
    used = {c.src for c in edit.cuts} | {c.data["sound"] for c in edit.cuts if "sound" in c.data}
    for name in used:
        if not name or name in (".", "..") or Path(name).name != name or ":" in name or "\\" in name:
            raise ValueError("原录编号必须为单一目录名")
    folder.mkdir(parents=True)
    hashes = {}
    data["takes"] = "takes"
    data["sources"] = {name: data["sources"][name] for name in sorted(used)}
    for key in sorted(used):
        print("归集", key, flush=True)
        src = edit.sources[key]
        # 基本信息足以离线合成。原始比赛路径、账号编号与未使用的录像不随包复制。
        plan = {k: src.meta[k] for k in ("demo_sha256", "map_name", "tickrate", "start_tick",
                                         "end_tick", "depth", "cameras") if k in src.meta}
        info = dict(plan=plan, streams=dict(take_dir="take0000"), fps=src.fps, clean_hud=True)
        prefix = folder/"takes"/key
        take = prefix/"take0000"
        for file, rel in ((src.movie, "beauty/video.mp4"), (src.audio, "audio.wav"),
                          (src.depth, "depth/video.mp4")):
            if file:
                dst = take/rel
                hashes[dst.relative_to(folder).as_posix()] = copy_file(file, dst)
        save(prefix/"plan.json", plan)
        save(prefix/"record_meta.json", info)
    music = folder/"music.wav"
    wavfile.write(music, SR, sound.score(edit.data, edit.base))
    hashes["music.wav"] = digest(music)
    data["music"] = [dict(file=music.name, sha256=hashes["music.wav"], at=0., start=0.,
                          length=edit.frames/FPS, db=0., fade=[0., 0.])]
    script = folder/"剪辑表.json"
    save(script, data)
    save(folder/"素材校验.json", hashes)
    engine = Path(__file__).resolve().parent
    for f in engine.iterdir():
        if f.suffix in (".py", ".js", ".html") or f.name in ("requirements.txt", "README.md"):
            copy_file(f, folder/"echoes"/f.name)
    checked = Edit(script)
    checked.log(folder)
    print("核验完成", len(hashes), "个素材文件，", checked.frames, "帧", flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("script", type=Path)
    ap.add_argument("destination", type=Path)
    args = ap.parse_args()
    collect(Edit(args.script), args.destination)
