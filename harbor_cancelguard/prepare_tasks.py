"""Copy Harbor tasks so their `main` container starts FROM the prebuilt `cancelguard-main` image.

Only the agent container's base image changes (python:3.12-slim + CancelGuard's preinstalled runtime);
the world, browser, scenario, solution and grader are byte-for-byte the originals.

  python harbor_cancelguard/prepare_tasks.py bench-ext/personal-agent-bench/tasks bench-ext/pab-tasks-cg
  python harbor_cancelguard/prepare_tasks.py bench-ext/personal-agent-bench/tasks bench-ext/pab-tasks-codex codex-main:1
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

BASE = "python:3.12-slim"
IMAGE = "cancelguard-main:1"


def main(src: str, dst: str, image: str = IMAGE) -> None:
    src_p, dst_p = Path(src), Path(dst)
    if dst_p.exists():
        shutil.rmtree(dst_p)
    shutil.copytree(src_p, dst_p)
    n = 0
    for df in dst_p.glob("*/environment/Dockerfile"):
        text = df.read_text(encoding="utf-8")
        if not text.startswith(f"FROM {BASE}"):
            raise SystemExit(f"Unexpected base image in {df}")
        df.write_text(text.replace(f"FROM {BASE}", f"FROM {image}", 1), encoding="utf-8")
        n += 1
    print(f"Prepared {n} tasks in {dst_p} (main FROM {image})")


if __name__ == "__main__":
    main(*sys.argv[1:4])
