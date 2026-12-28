"""批量复核时间线与已交付的片子，无需触发编码。"""
import argparse
from pathlib import Path

from catalog import read, sha, write
from generate import run


def check(book, output, width):
    styles = read(Path(__file__).with_name("styles.json"))
    rows = []
    for key, raw in sorted(book["clips"].items()):
        for style in styles:
            job = {"clip_id": key, "style": style}
            plan = run(job, book, output, width, plan_only=True)["plan"]
            expected = raw.get("ticks")
            if expected is None:
                unique = {e["id"]: e["tick"] for e in raw["events"]}
                expected = list(unique.values())
            if sorted(expected) != plan["ticks"] or plan["max_rounding_ms"] > 8.3334:
                raise ValueError(f"{key} {style} 时间线与原始事件不符")
            result = output / (key + "-" + style + "-" + plan["fingerprint"][:16])
            row = dict(clip=key, style=style, map=raw["map"], events=len(expected),
                       frames=plan["frames"], rounding_ms=plan["max_rounding_ms"],
                       angles=plan["camera_shots"], rendered=False)
            if result.exists():
                proof = read(result / "result.json")
                quality = read(result / "quality.json")
                if not (proof["fingerprint"] == plan["fingerprint"] and proof["passed"]
                        and quality["passed"] and quality["video"]["frames"] == plan["frames"]
                        and proof["sha256"] == sha(result / "highlight.mp4")
                        and proof["event_frames"] == plan["event_frames"]):
                    raise ValueError(f"{key} {style} 成片与验收记录不符")
                row.update(rendered=True, seconds=proof["render_seconds"],
                           fallback=proof.get("fallback"), delay_samples=proof["mux_delay"])
            rows.append(row)
            print(key, style, row["rendered"], flush=True)
    if not rows:
        raise ValueError("缺少可验收的素材")
    return dict(clips=len(book["clips"]), maps=sorted({r["map"] for r in rows}),
                events=sum(r["events"] for r in rows if r["style"] == next(iter(styles))),
                plans=len(rows), rendered=sum(r["rendered"] for r in rows),
                with_angles=sum(r["angles"] > 0 for r in rows),
                max_rounding_ms=max(r["rounding_ms"] for r in rows), details=rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="生成结果根目录")
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--width", type=int, default=1280)
    args = parser.parse_args()
    data = check(read(args.catalog), args.output, args.width)
    write(args.report, data)
    print({k: v for k, v in data.items() if k != "details"})
