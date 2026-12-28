"""跨 Agent 安装、校验与环境自检工具（兼容 Claude Code / Codex / Antigravity / .agents）。

默认只输出安装计划（dry-run），不会覆盖已存在且内容不同的同名目录。
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import sys

ROOT = Path(__file__).resolve().parent
REPO_ROOT = ROOT.parent
IDS = ("select", "record", "beat", "edit", "mix", "qc-export")
PREFIX = "cs2-clip-"

AGENT_TARGETS = {
    "claude": lambda: Path.home() / ".claude" / "skills",
    "codex": lambda: Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex")) / "skills",
    "antigravity": lambda: Path.home() / ".gemini" / "antigravity" / "skills",
    "agents": lambda: Path.home() / ".agents" / "skills",
}


def manifest(root: Path) -> dict[Path, str]:
    if root.is_symlink() or not root.is_dir():
        raise ValueError(f"不是独立技能目录：{root}")
    result: dict[Path, str] = {}
    for f in sorted(root.rglob("*")):
        if f.is_symlink():
            raise ValueError(f"不安装符号链接：{f.name}")
        if f.is_file() and "__pycache__" not in f.parts:
            result[f.relative_to(root)] = hashlib.sha256(f.read_bytes()).hexdigest()
    return result


def plan(folder: Path, names=IDS, src: Path = ROOT):
    result = []
    for key in dict.fromkeys(names):
        if key not in IDS:
            raise ValueError(f"未知技能：{key}")
        name = PREFIX + key
        source, target = src / name, folder / name
        skill_md = source / "SKILL.md"
        if not skill_md.is_file():
            raise ValueError(f"缺少 SKILL.md：{name}")
        body = skill_md.read_text(encoding="utf8")
        if (
            not re.match(r"^---\r?\nname: " + re.escape(name) + r"\r?\ndescription: .+\r?\n---\r?\n", body)
            or "[TODO" in body
            or not (source / "agents" / "openai.yaml").is_file()
        ):
            raise ValueError(f"技能结构或 frontmatter 不完整：{name}")
        files = manifest(source)
        for rel in files:
            allowed = (
                rel == Path("SKILL.md")
                or rel == Path("agents/openai.yaml")
                or (key == "qc-export" and rel == Path("assets/moments.html"))
                or (
                    len(rel.parts) == 2
                    and (
                        (rel.parts[0] == "scripts" and rel.suffix == ".py")
                        or (rel.parts[0] == "references" and rel.suffix == ".md")
                    )
                )
            )
            if not allowed:
                raise ValueError(f"未收录的技能文件：{name}/{rel.as_posix()}")
        state = "新增"
        if target.is_symlink() or target.is_file():
            state = "冲突"
        elif target.exists():
            state = "相同" if manifest(target) == files else "冲突"
        result.append((source, target, files, state))
    return result


def install(rows, *, force: bool = False) -> None:
    if not force and any(state == "冲突" for *_, state in rows):
        raise FileExistsError("存在同名且内容不同的技能目录，未写入任何文件。请比对后改用 --target 或传 --force 覆盖。")
    for source, dest, files, state in rows:
        if state == "相同":
            continue
        if state == "冲突" and force:
            if dest.is_symlink() or dest.is_file():
                dest.unlink()
            else:
                shutil.rmtree(dest)
        dest.mkdir(parents=True, exist_ok=False)
        for rel in sorted(files, key=lambda p: (p == Path("SKILL.md"), str(p))):
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            with (source / rel).open("rb") as original, target.open("xb") as out:
                shutil.copyfileobj(original, out)
        if manifest(dest) != files:
            raise ValueError(f"安装后散列校验未通过：{dest.name}")


def doctor() -> dict:
    """只读检查本机 Python、FFmpeg、依赖模块与可选 Windows HLAE/CS2 录制环境。"""
    py_ver = ".".join(map(str, sys.version_info[:3]))
    ffmpeg = os.environ.get("FFMPEG_BIN") or shutil.which("ffmpeg") or ""
    ffprobe = os.environ.get("FFPROBE_BIN") or shutil.which("ffprobe") or ""

    def has_mod(mod: str) -> bool:
        return importlib.util.find_spec(mod) is not None

    core_mods = {m: has_mod(m) for m in ("numpy", "scipy", "cv2", "av", "PIL", "demoparser2", "filelock")}
    mir_mods = {m: has_mod(m) for m in ("torch", "demucs", "beat_this")}

    hlae_exe = os.environ.get("HLAE_EXE", "").strip() or (shutil.which("HLAE") or shutil.which("HLAE.exe") or "")
    hlae_hook = os.environ.get("HLAE_HOOK_DLL", "").strip() or (
        str(Path(hlae_exe).parent / "x64" / "AfxHookSource2.dll") if hlae_exe else ""
    )
    cs2_game = os.environ.get("CS2_GAME_DIR", "").strip()
    cs2_exe = str(Path(cs2_game) / "bin" / "win64" / "cs2.exe") if cs2_game else ""

    recording_ready = (
        os.name == "nt"
        and bool(hlae_exe and Path(hlae_exe).is_file())
        and bool(hlae_hook and Path(hlae_hook).is_file())
        and bool(cs2_exe and Path(cs2_exe).is_file())
    )
    return {
        "repo_root": str(REPO_ROOT),
        "platform": sys.platform,
        "python": py_ver,
        "python_ok": sys.version_info >= (3, 11),
        "ffmpeg": ffmpeg or None,
        "ffprobe": ffprobe or None,
        "core_modules": core_mods,
        "mir_modules": mir_mods,
        "offline_basic_ok": bool(ffmpeg and ffprobe and sys.version_info >= (3, 11)),
        "offline_full_ok": bool(ffmpeg and ffprobe and all(core_mods.values())),
        "mir_ready": all(mir_mods.values()),
        "recording": {
            "windows": os.name == "nt",
            "HLAE_EXE": hlae_exe or None,
            "HLAE_EXE_ok": bool(hlae_exe and Path(hlae_exe).is_file()),
            "HLAE_HOOK_DLL": hlae_hook or None,
            "HLAE_HOOK_DLL_ok": bool(hlae_hook and Path(hlae_hook).is_file()),
            "CS2_GAME_DIR": cs2_game or None,
            "CS2_EXE_ok": bool(cs2_exe and Path(cs2_exe).is_file()),
            "ready": recording_ready,
        },
        "skills_valid": [PREFIX + k for k in IDS if (ROOT / (PREFIX + k) / "SKILL.md").is_file()],
    }


def _print_doctor(info: dict) -> None:
    mark = lambda ok: "OK" if ok else "缺失"
    print("=== cs2-clip-kit 环境自检 ===")
    print(f"仓库目录 : {info['repo_root']}")
    print(f"Python   : {info['python']} ({mark(info['python_ok'])}，建议 >= 3.11)")
    print(f"FFmpeg   : {info['ffmpeg'] or '未找到'} ({mark(bool(info['ffmpeg']))})")
    print(f"FFprobe  : {info['ffprobe'] or '未找到'} ({mark(bool(info['ffprobe']))})")
    print("核心模块 :", ", ".join(f"{k}={mark(v)}" for k, v in info["core_modules"].items()))
    print("MIR 可选 :", ", ".join(f"{k}={mark(v)}" for k, v in info["mir_modules"].items()))
    rec = info["recording"]
    if rec["windows"]:
        print(
            "Windows 实录 :",
            f"HLAE_EXE={mark(rec['HLAE_EXE_ok'])}, "
            f"HLAE_HOOK_DLL={mark(rec['HLAE_HOOK_DLL_ok'])}, "
            f"CS2_GAME_DIR={mark(rec['CS2_EXE_ok'])}",
        )
    else:
        print("Windows 实录 : 当前非 Windows，仅可使用跨平台离线分析/剪辑/混音/导出能力")
    print(f"内置技能 ({len(info['skills_valid'])}) : {', '.join(info['skills_valid'])}")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    dest_group = p.add_mutually_exclusive_group()
    dest_group.add_argument(
        "--agent",
        choices=tuple(AGENT_TARGETS),
        default="agents",
        help="目标 Agent 技能目录（默认 agents -> ~/.agents/skills；支持 claude/codex/antigravity/agents）",
    )
    dest_group.add_argument("--target", type=Path, help="显式指定安装目标目录（优先级高于 --agent）")
    p.add_argument("--only", nargs="+", choices=IDS, help="只安装或校验指定技能")
    p.add_argument("--force", action="store_true", help="配合 --install 使用，覆盖已有不同内容的同名技能")
    p.add_argument("--json", action="store_true", help="配合 --doctor 输出 JSON")
    action = p.add_mutually_exclusive_group()
    action.add_argument("--install", action="store_true", help="写入技能并做逐文件 SHA-256 校验")
    action.add_argument("--verify", action="store_true", help="核对已安装技能与源文件是否逐文件一致")
    action.add_argument("--doctor", action="store_true", help="检查 Python / FFmpeg / 依赖库与 HLAE 录制环境")
    a = p.parse_args(argv)

    if a.doctor:
        info = doctor()
        if a.json:
            print(json.dumps(info, ensure_ascii=False, indent=2))
        else:
            _print_doctor(info)
        return 0 if info["offline_basic_ok"] else 1

    dest = (a.target if a.target is not None else AGENT_TARGETS[a.agent]()).resolve()
    print("目标目录", dest)
    rows = plan(dest, a.only or IDS)
    for source, _, files, state in rows:
        print(state, source.name, len(files), "个文件")
    if a.install:
        install(rows, force=a.force)
        rows = plan(dest, a.only or IDS)
    if a.install or a.verify:
        if any(state != "相同" for *_, state in rows):
            raise SystemExit("尚有技能缺失或与源文件不同")
        print("逐文件散列一致", len(rows), "项")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
