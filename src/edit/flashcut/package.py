"""离线封装节目生成器，仅读取清单指定的源码与配置。"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

HERE = Path(__file__).resolve().parent
FILES = (
    "__init__.py", "catalog.py", "generate.py", "native.py", "planner.py",
    "styles.json", "index_local.py", "launch.pyw", "start.cmd", "acceptance.py",
    "README.md", "tests/test_flashcut.py", "package.py", "engine.lock.json",
)


def package(engine, output):
    lock = json.loads((HERE / "engine.lock.json").read_bytes())
    entries = {path: (HERE / path).read_bytes() for path in FILES}
    for name, expected in lock["files"].items():
        data = (engine / name).read_bytes().replace(b"\r\n", b"\n")
        if sha256(data).hexdigest() != expected:
            raise ValueError(f"引擎与验收版本不一致 {name}")
        entries["echoes/" + name] = data
    manifest = {k: sha256(v).hexdigest() for k, v in entries.items()}
    entries["manifest.json"] = json.dumps(manifest, indent=2).encode()
    with ZipFile(output, "x", compression=ZIP_DEFLATED) as z:
        for name, data in entries.items():
            z.writestr("flashcut/" + name, data)
    with ZipFile(output) as z:
        bad = z.testzip()
        if bad:
            raise RuntimeError(f"封装校验失败 {bad}")
    print(output, len(entries), "个文件")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    package(args.engine, args.output)
