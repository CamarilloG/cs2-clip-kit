"""通过 HLAE (AfxHookSource2) 启动 CS2 并录制 Demo 原生多流素材。

用法：
  python src/record/hlae_record.py <demo.dem> <player_query> <out_dir> [--round N] [--fps 120] [--res 1920x1080]

需通过环境变量指定（或放到系统 PATH / 默认 Steam 目录）：
  HLAE_EXE        HLAE.exe 路径
  HLAE_HOOK_DLL   AfxHookSource2.dll 路径（默认从 HLAE_EXE 同级 x64/ 推断）
  CS2_GAME_DIR    CS2 的 game 目录（含 bin/win64/cs2.exe 与 csgo/cfg）
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

from filelock import FileLock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__)))); import _paths  # noqa: E401,E402  src 各子目录进 sys.path
import hlae_cam as hc  # noqa: E402

def _detect_cs2_game_dir() -> str:
    env = os.environ.get("CS2_GAME_DIR", "").strip()
    if env:
        return env
    for cand in (
        r"C:\Program Files (x86)\Steam\steamapps\common\Counter-Strike Global Offensive\game",
        r"C:\Steam\steamapps\common\Counter-Strike Global Offensive\game",
        r"D:\SteamLibrary\steamapps\common\Counter-Strike Global Offensive\game",
    ):
        if os.path.isdir(cand):
            return cand
    return ""


def _detect_hlae_exe() -> str:
    env = os.environ.get("HLAE_EXE", "").strip()
    if env:
        return env
    found = shutil.which("HLAE") or shutil.which("HLAE.exe")
    if found:
        return found
    return ""


HLAE_EXE = _detect_hlae_exe()
HLAE_HOOK = os.environ.get("HLAE_HOOK_DLL", "").strip() or (
    os.path.join(os.path.dirname(HLAE_EXE), "x64", "AfxHookSource2.dll") if HLAE_EXE else ""
)
CS2_GAME = _detect_cs2_game_dir()
CS2_EXE = os.path.join(CS2_GAME, "bin", "win64", "cs2.exe") if CS2_GAME else ""
CS2_CFG_DIR = os.path.join(CS2_GAME, "csgo", "cfg") if CS2_GAME else ""


def _running(name: str) -> bool:
    if os.name != "nt":
        return False
    out = subprocess.check_output(["tasklist", "/FI", f"IMAGENAME eq {name}", "/NH", "/FO", "CSV"])
    return (f'"{name}",'.encode() in out.lower())


def wait_for_completion(out_dir: Path, timeout_sec: int) -> None:
    """导演脚本结束后游戏自行退出。只检查本次新录制，不使用历史 console.log。"""
    started = time.monotonic()
    seen = False
    while time.monotonic() - started < timeout_sec:
        active = _running("cs2.exe")
        produced = any(out_dir.glob("take*/beauty/video.mp4"))
        if not active and (seen or produced):
            if not produced:
                raise RuntimeError("CS2 已退出，未生成录像")
            return
        if not active and time.monotonic() - started > 90:
            raise RuntimeError("本次录制未启动 CS2")
        seen |= active
        time.sleep(2)
    raise TimeoutError("录制超时。未强制关闭任何进程，请检查本次录制窗口。")


def find_recorded_streams(out_dir: str) -> dict[str, str]:
    takes = sorted(glob.glob(os.path.join(out_dir, "take*")))
    if not takes:
        raise RuntimeError(f"No take* folder produced under {out_dir}")
    take = takes[-1]
    beauty = os.path.join(take, "beauty", "video.mp4")
    depth = os.path.join(take, "depth", "video.mp4")
    viewmodel = os.path.join(take, "viewmodel", "video.mp4")
    players = os.path.join(take, "players", "video.mp4")
    audio = os.path.join(take, "audio.wav")
    camio = os.path.join(out_dir, "camio_export.cam")
    if not os.path.exists(camio):
        camio = os.path.join(take, "camio_export.cam")
    if not os.path.exists(beauty):
        raise RuntimeError(f"Missing beauty video: {beauty}")
    return {
        "take_dir": take,
        "beauty": beauty,
        "depth": depth if os.path.exists(depth) else "",
        "viewmodel": viewmodel if os.path.exists(viewmodel) else "",
        "players": players if os.path.exists(players) else "",
        "audio": audio if os.path.exists(audio) else "",
        "camio": camio if os.path.exists(camio) else "",
    }


def stretch_4_3_video(src_mp4: str, dst_mp4: str, target_w: int = 1920, target_h: int = 1080) -> str:
    """Stretch a 4:3 recorded stream horizontally to 16:9 (pro-player stretched look)."""
    ff = os.environ.get("FFMPEG_BIN") or shutil.which("ffmpeg") or "ffmpeg"
    subprocess.run(
        [
            ff, "-v", "error", "-y", "-i", src_mp4,
            "-vf", f"scale={target_w}:{target_h}:flags=lanczos,setsar=1",
            "-c:v", "libx264", "-preset", "fast", "-crf", "15", "-pix_fmt", "yuv420p",
            dst_mp4,
        ],
        check=True,
    )
    return dst_mp4


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("demo")
    ap.add_argument("player")
    ap.add_argument("out_dir")
    ap.add_argument("--round", type=int, default=0)
    ap.add_argument("--max-kills", type=int, default=0, help="Limit to first N kills in round (0 = all)")
    ap.add_argument("--fps", type=int, default=120, help="HLAE host_framerate (60/120/240)")
    ap.add_argument("--res", default="1920x1080", help="WIDTHxHEIGHT")
    ap.add_argument("--aspect", choices=["16:9", "4:3", "9:16"], default="16:9", help="Recording aspect ratio")
    ap.add_argument("--no-stretch-43", action="store_true", help="Skip 4:3 -> 16:9 post-stretch")
    ap.add_argument("--cam-mode", choices=["auto", "classic", "cinematic", "pov"], default="auto")
    ap.add_argument("--export-camio", action="store_true", help="Export camera trajectory via HLAE mirv_camio")
    ap.add_argument("--no-depth", action="store_true")
    ap.add_argument("--viewmodel-matte", action="store_true", help="Export viewModelMatte stream")
    ap.add_argument("--players-matte", action="store_true", help="Export playersMatte stream")
    ap.add_argument("--all-mattes", action="store_true", help="Export depth + viewModelMatte + playersMatte")
    ap.add_argument("--sky-preset", choices=["day", "night"], default="day", help="HLAE mirv_sky preset")
    ap.add_argument("--clean-hud", action="store_true", help="Hide all native CS2 HUD & deathnotices (for custom HUD)")
    ap.add_argument("--tick-range", type=int, nargs=2, metavar=("START", "END"), help="第一人称录制范围，左闭右开")
    ap.add_argument("--plan-only", action="store_true")
    args = ap.parse_args(argv)
    if args.fps <= 0:
        ap.error("--fps 必须为正")

    if args.all_mattes:
        args.viewmodel_matte = True
        args.players_matte = True

    aspect_cfg = hc.resolve_aspect_settings(args.aspect, args.res)
    w, h = int(aspect_cfg["width"]), int(aspect_cfg["height"])

    out_dir = os.path.abspath(args.out_dir)
    if args.tick_range:
        if args.cam_mode != "pov" or args.max_kills:
            ap.error("--tick-range 仅适用于连续第一人称，不能同时限制击杀数")
        plan = hc.plan_pov(args.demo, args.player, args.round, *args.tick_range, aspect=args.aspect,
                           res_str=args.res, export_camio=args.export_camio)
    else:
        plan = hc.analyze_round(
            args.demo, args.player, round_num=args.round, max_kills=args.max_kills,
            cam_mode=args.cam_mode, aspect=args.aspect, res_str=args.res, export_camio=args.export_camio,
        )
    if os.path.isdir(out_dir) and os.listdir(out_dir):
        raise FileExistsError(f"录制目录非空，保留已有内容，请换用新目录 {out_dir}")
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "plan.json"), "x", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False, indent=2)

    print(
        f"[HLAE Plan] {plan['map_name']} R{plan['round']} | player={plan['player_name']} "
        f"| kills={len(plan['kills'])} | ticks={plan['start_tick']}..{plan['end_tick']} "
        f"({(plan['end_tick'] - plan['start_tick']) / hc.TICKRATE:.2f}s) | aspect={args.aspect} ({w}x{h}) "
        f"| camio={args.export_camio}"
    )
    for s in plan["shots"]:
        safe = s.get("safety", {})
        safe_txt = f" safe_r={safe.get('safe_radius')}" if safe else ""
        print(f"  shot {s['kind']:9s} ticks {s['start_tick']}..{s['end_tick']} ({s['duration_sec']}s) ts={s.get('timescale', 1.0)}{safe_txt}")
    js_code = hc.build_director_js(
        plan,
        out_dir,
        fps=args.fps,
        record_depth=not args.no_depth,
        record_viewmodel=args.viewmodel_matte,
        record_players=args.players_matte,
        sky_preset=args.sky_preset,
        clean_hud=args.clean_hud,
        export_camio=args.export_camio,
    )
    if args.plan_only:
        Path(out_dir, "afx_director_preview.js").write_text(js_code, encoding="utf-8")
        return 0

    for env_name, f in (("HLAE_EXE", HLAE_EXE), ("HLAE_HOOK_DLL", HLAE_HOOK), ("CS2_GAME_DIR", CS2_EXE)):
        if not f or not os.path.isfile(f):
            raise FileNotFoundError(
                f"未找到录制必需文件（{env_name}）：{f or '未配置'}。"
                f"请先设置环境变量 HLAE_EXE、HLAE_HOOK_DLL（可选）与 CS2_GAME_DIR。"
            )
    stem = "afx_highlight_" + uuid4().hex
    js_path = Path(CS2_CFG_DIR, stem + ".js")
    cfg_path = js_path.with_suffix(".cfg")
    # CS2 的 cfg 目录是全局的。同一时刻只允许本机一个录制任务。
    Path(_paths.ROOT, "outputs").mkdir(exist_ok=True)
    with FileLock(os.path.join(_paths.ROOT, "outputs", ".hlae-record.lock"), timeout=0):
        if _running("cs2.exe") or _running("hlae.exe"):
            raise RuntimeError("CS2 或 HLAE 正在运行，跳过本次启动，不干预已有会话")
        t0 = time.monotonic()
        try:
            js_path.write_text(js_code, encoding="utf-8")
            cfg_path.write_text(
                f'log_flags General +donotecho\ncl_demo_predict 0\nmirv_script_load "{js_path.as_posix()}"\n'
                f'playdemo "{plan["demo"]}"\n', encoding="utf-8")
            cmd_line = (
                f"-steam -insecure +sv_lan 1 -novid -sw -w {w} -h {h} "
                f"-afxDisableSteamStorage +exec {cfg_path.name}"
            )
            print(f"[HLAE] Launching CS2 ({w}x{h} @ {args.fps}fps)...", flush=True)
            proc = subprocess.Popen([
                HLAE_EXE, "-customLoader", "-noGui", "-autoStart", "-hookDllPath", HLAE_HOOK,
                "-programPath", CS2_EXE, "-cmdLine", cmd_line,
            ])
            duration = (plan["end_tick"] - plan["start_tick"]) / plan["tickrate"]
            wait_for_completion(Path(out_dir), max(420, int(duration * 18 + 120)))
            proc.wait(timeout=30)
        finally:
            for tmp in (js_path, cfg_path):
                tmp.unlink(missing_ok=True)

    streams = find_recorded_streams(out_dir)
    if not streams["audio"] or (args.players_matte and not streams["players"]):
        raise RuntimeError("录制缺少要求的音频或人物流")
    if aspect_cfg["post_stretch_4_3"] and not args.no_stretch_43:
        tw, th = aspect_cfg["stretch_target"]
        stretched = os.path.join(streams["take_dir"], "beauty", "video_43_stretched.mp4")
        stretch_4_3_video(streams["beauty"], stretched, target_w=tw, target_h=th)
        streams["beauty_raw_43"] = streams["beauty"]
        streams["beauty"] = stretched
        w, h = tw, th

    meta = {
        "plan": plan,
        "clean_hud": args.clean_hud,
        "sky_preset": args.sky_preset,
        "fps": args.fps,
        "width": w,
        "height": h,
        "aspect": args.aspect,
        "aspect_config": aspect_cfg,
        "export_camio": args.export_camio,
        "elapsed_sec": round(time.monotonic() - t0, 1),
        "streams": streams,
    }
    with open(os.path.join(out_dir, "record_meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    print(f"[HLAE] Done in {meta['elapsed_sec']}s -> {streams['beauty']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
