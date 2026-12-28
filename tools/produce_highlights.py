"""从本地 Demo 选段、录制、质检和出片。"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import _paths  # noqa: E402
import highlight_capture as capture  # noqa: E402
from highlight_plan import analyze_match, select_rounds  # noqa: E402
from highlight_qc import alternate_shots  # noqa: E402
from highlight_render import FILES, STYLES, produce  # noqa: E402
from highlight_timeline import build_timeline  # noqa: E402


def options(parser, default_out):
    parser.add_argument("--out", type=Path, default=default_out, help="共用批次目录。保留历史录像与成片")
    parser.add_argument("--count", type=int, default=4, help="每场自动选段上限")
    parser.add_argument("--rounds", type=int, nargs="+", help="单场时指定回合顺序")
    parser.add_argument("--picks", nargs="+", help="跨场合成一条，例如 m2r13 m3r14 m4r17")
    parser.add_argument("--versions", choices=tuple(FILES), nargs="+", default=["original"])
    parser.add_argument("--style", choices=STYLES, default="original")
    parser.add_argument("--bgm", type=Path, default=None, help="配乐文件路径（输出 beat 版本时必填，旁需有同名 .beats.json）")
    parser.add_argument("--archive", type=Path, help="旧多机位工作目录，组织为 m1/rec_r09 等")
    parser.add_argument("--replays", nargs="+", help="录制对手视角以备复核，例如 m4r17_k3")
    parser.add_argument("--approved", nargs="+", help="已人工复核的回看文件指纹，见回看清单")
    parser.add_argument("--no-review", action="store_true", help="忽略复盘页与小地图")
    parser.add_argument("--compare", action="store_true", help="在复盘页增加同源原色和单项调色盲选")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--plan-only", action="store_true", help="只做候选分析，不录制、不渲染")
    group.add_argument("--record-only", action="store_true", help="只录制和质检")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--reuse-only", action="store_true", help="只使用已有主录，不启动游戏")
    group.add_argument("--force-rec", action="store_true", help="新建目录重录，不覆盖已有素材")


def _save(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False), encoding="utf8")


def picks(matches, args):
    if args.picks:
        if args.rounds:
            raise ValueError("--picks 与 --rounds 不可同时指定")
        group = []
        for key in args.picks:
            hit = re.fullmatch(r"(m[0-9]+)r([0-9]+)", key)
            if not hit or hit[1] not in matches:
                raise ValueError(f"未知场次或回合 {key}")
            match = matches[hit[1]]
            n = int(hit[2])
            group.append((f"{hit[1]}r{n:02}", match, select_rounds(match, rounds=[n])[0]))
        if len(set(v[0] for v in group)) != len(group):
            raise ValueError("选段重复")
        return {"精选": group}
    if args.rounds and len(matches) != 1:
        raise ValueError("--rounds 只适用于单场")
    return {name: [(f"{name}r{c['round']:02}", m, c)
                   for c in select_rounds(m, args.count, args.rounds)] for name, m in matches.items()}


def _beats(bgm):
    if not bgm:
        raise ValueError("生成 beat 版本时请通过 --bgm 指定配乐文件")
    data = json.loads(bgm.with_suffix(".beats.json").read_bytes())
    beats = data["beats"]
    if (not bgm.is_file() or not beats or any(not math.isfinite(t) or t < 0 for t in beats)
            or sorted(set(beats)) != beats):
        raise ValueError("配乐或同名节拍文件无效")
    return beats


def run_batch(args, sources):
    """sources 是按顺序排列的 m1、m2 等场次到 (demo, 玩家) 的映射。"""
    root = args.out.resolve()
    root.mkdir(exist_ok=True, parents=True)
    matches = {k: analyze_match(str(Path(p).resolve()), player) for k, (p, player) in sources.items()}
    groups = picks(matches, args)
    selected = {k for rows in groups.values() for k, m, c in rows}
    replay_ids = set(args.replays or [])
    for name in replay_ids:
        key, sep, i = name.partition("_k")
        if not sep or key not in selected or not i.isdecimal() or int(i) < 1:
            raise ValueError(f"无效的回看请求 {name}")
        c = next(c for rows in groups.values() for k, _, c in rows if k == key)
        if int(i) > len(c["kills"]):
            raise ValueError(f"击杀序号超出范围 {name}")
    if args.compare and (args.no_review or args.record_only or args.plan_only):
        raise ValueError("调色对照需要生成复盘页")
    if args.approved and (not replay_ids or args.no_review):
        raise ValueError("复核指纹需要与 --replays 和复盘页同时使用")
    if len(set(args.versions)) != len(args.versions):
        raise ValueError("输出版本重复")
    beats = _beats(args.bgm) if "beat" in args.versions and not args.plan_only else []
    _save(capture.new_path(root, "候选分析.json"), matches)
    opts = dict(force=args.force_rec, reuse_only=args.reuse_only)
    results = {}
    pages = {}
    for name, choices in groups.items():
        print(f"{name} 选段", [(k, len(c["kills"]), c["score"]) for k, m, c in choices], flush=True)
        if args.plan_only:
            continue
        items, audit = [], {}
        for key, m, c in choices:
            take = capture.main_take(root, key, m, c, **opts)
            items.append((key, m, c, take))
            if args.archive:
                d = args.archive / key.split("r")[0] / f'rec_r{c["round"]:02}'
                if d.is_dir():
                    try:
                        audit[key] = alternate_shots(d, c, m, root / "qc")
                    except (KeyError, OSError, ValueError, subprocess.CalledProcessError) as err:
                        audit[key] = [dict(status="reject", reasons=[f"旧镜头不可用 {err}"])]
                        print(f"{key} 已回退到主录，{err}")
        tl = build_timeline(items, beats)
        destination = capture.new_path(root, name + ("-质检" if args.record_only else ""))
        from highlight_review import prepare_replays, review_page, compare_grades, write_page
        replays = prepare_replays(root, items, tl, replay_ids, args.approved, **opts)
        if args.record_only:
            destination.mkdir()
            _save(destination / "timeline.json", tl)
        else:
            report = produce(tl, {k: t for k, m, c, t in items}, destination,
                             versions=args.versions, bgm=args.bgm, style=args.style)
            if not args.no_review:
                pairs = compare_grades(destination, tl, items) if args.compare else []
                pages[name] = review_page(destination, tl, items, report, replays, pairs)
        _save(destination / "镜头审核.json", dict(primary="pov", alternatives=audit, replays=replays))
        print(f"已完成 {destination}", flush=True)
        results[name] = destination
    if len(pages) > 1:
        folders = {f"第 {int(k[1:])} 场": results[k] for k in pages}
        for k, data in pages.items():
            write_page(results[k], data, folders)
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description="本地 Demo 高光，默认第一人称原色与原声")
    parser.add_argument("demo", type=Path)
    parser.add_argument("--player", required=True, help="SteamID 或可唯一匹配的昵称")
    options(parser, ROOT / "outputs/highlights")
    args = parser.parse_args(argv)
    run_batch(args, {"m1": (args.demo, args.player)})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
