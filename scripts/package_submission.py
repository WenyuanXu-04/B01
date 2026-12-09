"""Create a minimal source-only B-board package with executable run.sh (@req REQ-43)."""
from __future__ import annotations

import argparse
import re
from pathlib import Path
from stat import S_IFREG
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
ROOT_FILES = ("Dockerfile", "run.sh", "requirements.txt")
SUPPORT = (
    "p0_task1.py", "p1_assertions.py", "p1_retrieval.py", "p2_assertions.py",
    "p5_candidates.py", "p5_graphs.py", "p5_retrieval.py", "p7_retrieval.py", "p7_scoring.py",
)
DEFAULT_ENV = b"LLM_MODEL=Qwen/Qwen3-4B-AWQ\nLLM_BASE_URL=\nLLM_API_KEY=\n"


def package(output: Path):
    if output.suffix != ".zip" or not re.fullmatch(r"[\w.-]+_code_[\w.-]+", output.stem):
        raise ValueError("expected <team_name>_code_<version>.zip")
    root = output.stem
    files = [*(ROOT / name for name in ROOT_FILES), *(ROOT / "scripts" / name for name in SUPPORT),
             *sorted((ROOT / "src").rglob("*.py"))]
    bundle = {path.relative_to(ROOT).as_posix(): path.read_bytes() for path in files}
    bundle["README.md"] = (ROOT / "docs/b_board_readme.md").read_bytes()
    bundle[".env"] = DEFAULT_ENV
    if b"\r" in bundle["run.sh"] or not bundle["run.sh"].startswith(b"#!/bin/sh\n"):
        raise ValueError("run.sh must be a POSIX shell script with LF line endings")
    output.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(output, "x") as archive:
        for name, data in sorted(bundle.items()):
            entry = ZipInfo(f"{root}/{name}")
            entry.create_system = 3
            mode = 0o755 if name == "run.sh" else 0o644
            entry.external_attr = (S_IFREG | mode) << 16
            archive.writestr(entry, data, compress_type=ZIP_DEFLATED)
    return len(bundle)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    print(f"Packaged {package(args.output)} files in {args.output}")


if __name__ == "__main__":
    main()
