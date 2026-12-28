"""离线回放专用。每条轨道只控制一个机位，可在同一次回放里分时换景。"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from uuid import uuid4

import numpy as np
from scipy.interpolate import PchipInterpolator

RATE = 64


def trajectory(keys, start, stop):
    """关键帧为 [tick, x, y, z, lookX, lookY, lookZ, fov, roll]。在世界坐标中插值。"""
    keys = np.asarray(keys, float)
    if (keys.ndim != 2 or keys.shape[1] != 9 or len(keys) < 2 or not np.isfinite(keys).all()
            or np.any(np.diff(keys[:, 0]) <= 0) or keys[0, 0] != start or keys[-1, 0] != stop
            or np.any((keys[:, 7] < 12) | (keys[:, 7] > 140))):
        raise ValueError(f"机位关键帧无效 {start}..{stop}")
    data = PchipInterpolator(keys[:, 0], keys[:, 1:])(np.arange(start, stop + 1))
    if np.any(np.linalg.norm(data[:, :3]-data[:, 3:6], axis=1) < 1):
        raise ValueError("相机位置与视点重合")
    return data.round(4).tolist()


def build_js(plan, out: Path, depth=True):
    lo, hi, fps = [int(plan[v]) for v in ("start_tick", "end_tick", "fps")]
    if not (0 < lo < hi and fps in (60, 120, 180, 240) and hi-lo <= 90*RATE):
        raise ValueError("回放时间或帧率无效")
    dest = out.resolve().as_posix()
    if any(ch in dest for ch in '";\n\r'):
        raise ValueError("录制路径含控制字符")
    cuts = plan.get("cameras", [])
    names = plan.get("pov_names", [])
    if not isinstance(names, list) or not all(isinstance(x, str) and x.strip() for x in names):
        raise ValueError("第一视角须填写游戏内显示名")
    if bool(cuts) == bool(names):
        raise ValueError("每次录制只接受一种视角")
    if cuts and (cuts[0][0][0] != lo or cuts[-1][-1][0] != hi):
        raise ValueError("机位表须覆盖整次录制")
    tracks, scheduled = [], []
    prev = lo
    for i, keys in enumerate(cuts):
        start, stop = int(keys[0][0]), int(keys[-1][0])
        if start != prev or stop <= start:
            raise ValueError("分镜时间不连续")
        tracks.append(trajectory(keys, start, stop))
        scheduled.append(f'mirv_cmd addAtTick {start} "echoes_cut {i}"')
        prev = stop

    config = [
        "cl_demo_predict 0; cl_drawhud 0; spec_show_xray 0; tv_nochat 1; demoui 0",
        'mirv_streams settings add ffmpeg echoRgb "-c:v libx264 -pix_fmt yuv420p -preset veryfast '
        '-crf 14 -threads 5 {QUOTE}{AFX_OUTPUT_FILE}{QUOTE}"',
        f'mirv_streams record name "{dest}"', "mirv_streams record screen enabled 0",
        "mirv_streams record startMovieWav 1", "mirv_streams add normal beauty",
        "mirv_streams edit beauty capture beforeUi", "mirv_streams edit beauty settings echoRgb",
    ]
    if depth:
        config.extend([
            "mirv_streams add depth depth", "mirv_streams edit depth capture beforeUi",
            "mirv_streams edit depth depthMode linear", "mirv_streams edit depth depthChannels gray",
            "mirv_streams edit depth depthVal 4", "mirv_streams edit depth depthValMax 1024",
            "mirv_streams edit depth settings echoRgb",
        ])
    config.extend([
        "mirv_cmd clear",
        f'mirv_cmd addAtTick {max(0,lo-12)} "spec_mode {2 if names else 4}; host_framerate {fps}; demo_timescale 1"',
        *scheduled,
        f'mirv_cmd addAtTick {lo} "mirv_snd_timescale 1; mirv_streams record start"',
        f'mirv_cmd addAtTick {hi} "mirv_streams record end; host_framerate 0; quit"',
        f"demo_gototick {max(0, lo-96)}",
    ])
    script = Path(__file__).with_name("camera.js").read_text(encoding="utf8")
    return script.replace("/*TRACKS*/null", json.dumps(tracks, separators=(",", ":"))).replace(
        "/*FPS*/120", str(fps)).replace("/*COMMANDS*/null", json.dumps(config)).replace(
        "/*NAMES*/[]", json.dumps([s.strip() for s in names]))


def active(name):
    rows = subprocess.check_output(["tasklist", "/FI", f"IMAGENAME eq {name}", "/NH", "/FO", "CSV"])
    return f'"{name}",'.encode() in rows.lower()


def record(spec, dest: Path, data: Path, preview=False):
    key = spec["id"]
    if not re.fullmatch("[a-z0-9_-]+", key):
        raise ValueError("录制编号只接受英文小写、数字、下划线和连字符")
    out = dest / key
    if out.exists():
        if (out/"record_meta.json").exists():
            previous = json.loads((out/"plan.json").read_bytes())
            if previous == spec:
                print("已有同一录制", key, flush=True)
                return
        raise FileExistsError(f"保留已有目录，请换编号 {out}")
    demo = Path(spec["demo"]).resolve(strict=not preview)
    if demo.suffix.lower() != ".dem" or any(c in str(demo) for c in '";\n\r'):
        raise ValueError("回放路径无效")
    js = build_js(spec, out, spec.get("depth", True))
    if not preview and spec.get("demo_sha256"):
        with demo.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != spec["demo_sha256"].lower():
                raise ValueError(f"回放散列不相符 {demo}")
    out.mkdir(parents=True)
    (out/"plan.json").write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf8")
    if preview:
        (out/"preview.js").write_text(js, encoding="utf8")
        return
    from filelock import FileLock
    src = Path(__file__).resolve().parents[2]
    if not (src/"_paths.py").is_file():
        src = data.resolve()/"src"
    sys.path.insert(0, str(src))
    import _paths  # noqa: F401
    import hlae_record as hr

    for binary in (hr.HLAE_EXE, hr.HLAE_HOOK, hr.CS2_EXE):
        if not Path(binary).is_file():
            raise FileNotFoundError(binary)
    lock = data/"outputs"/".hlae-record.lock"
    lock.parent.mkdir(exist_ok=True, parents=True)
    script = Path(hr.CS2_CFG_DIR)/("echoes_" + uuid4().hex + ".js")
    cfg = script.with_suffix(".cfg")
    t0 = time.monotonic()
    with FileLock(str(lock), timeout=0):
        if active("cs2.exe") or active("hlae.exe"):
            raise RuntimeError("已有游戏或录制进程，本次不启动")
        try:
            script.write_text(js, encoding="utf8")
            cfg.write_text(f'cl_demo_predict 0\nmirv_script_load "{script.as_posix()}"\n'
                           f'playdemo "{demo.as_posix()}"\n', encoding="utf8")
            cmd = (f"-steam -insecure +sv_lan 1 -novid -sw -w 1920 -h 1080 "
                   f"-afxDisableSteamStorage +exec {cfg.name}")
            print("回放", key, flush=True)
            proc = subprocess.Popen([
                hr.HLAE_EXE, "-customLoader", "-noGui", "-autoStart", "-hookDllPath", hr.HLAE_HOOK,
                "-programPath", hr.CS2_EXE, "-cmdLine", cmd,
            ])
            seen = False
            duration = (spec["end_tick"] - spec["start_tick"]) / RATE
            while True:
                running = active("cs2.exe")
                elapsed = time.monotonic()-t0
                if not running and (seen or elapsed > 100):
                    break
                if elapsed > 380 + duration * 32:
                    raise TimeoutError("回放超时，未强制关闭进程")
                seen |= running
                time.sleep(2)
            proc.wait(timeout=30)
        finally:
            script.unlink(missing_ok=True)
            cfg.unlink(missing_ok=True)
    streams = hr.find_recorded_streams(str(out))
    if not streams["audio"] or (spec.get("depth", True) and not streams.get("depth")):
        raise RuntimeError("回放缺少分轨")
    result = {"plan": spec, "streams": streams, "fps": spec["fps"], "clean_hud": True,
              "elapsed_sec": round(time.monotonic()-t0, 1)}
    (out/"record_meta.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8")
    print(key, result["elapsed_sec"], flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("manifest", type=Path)
    ap.add_argument("output", type=Path)
    ap.add_argument("--data", type=Path, required=True, help="素材库项目根目录，供录制进程共享锁")
    ap.add_argument("--ids", nargs="+")
    ap.add_argument("--preview", action="store_true")
    args = ap.parse_args()
    plan = json.loads(args.manifest.read_bytes())
    for spec in plan:
        if args.ids and spec["id"] not in args.ids:
            continue
        record(spec, args.output.resolve(), args.data.resolve(), args.preview)


if __name__ == "__main__":
    main()
