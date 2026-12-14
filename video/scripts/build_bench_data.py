"""Parse benchmark/results/{full50,clean25,val25}_summary.md into video/src/data/bench.json."""
from __future__ import annotations

import json
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
RES = REPO / "benchmark" / "results"
OUT = Path(__file__).resolve().parents[1] / "src" / "data" / "bench.json"

# "What changed" per stage, condensed from the README progression table.
LESSONS = {
    "v0": "Baseline agent",
    "v1": "Form-fill, wait & email-reply tools",
    "v2": "Scroll + collapsed <details> observer",
    "v3": "Re-expand after redirects, pause/hold gateways",
    "v4": "Modal-occlusion viewport observer",
}


def stage_rows(text: str) -> dict[str, dict]:
    rows = {}
    for m in re.finditer(
        r"^\| \*\*(v\d)\*\* \| (\d+)/(\d+) \([\d.]+%\) \| (\d+)/\d+ \([\d.]+%\) \| ([\d.]+) \| ([\d.]+)s \| ([\d,]+) \|",
        text,
        re.M,
    ):
        v, task, total, trusted, steps, secs, tokens = m.groups()
        rows[v] = {
            "id": v,
            "task": int(task),
            "trusted": int(trusted),
            "total": int(total),
            "avgSteps": float(steps),
            "avgTime": float(secs),
            "tokens": int(tokens.replace(",", "")),
        }
    return rows


def main() -> None:
    full = (RES / "full50_summary.md").read_text()
    stages = stage_rows(full)
    splits = {s: stage_rows((RES / f"{s}_summary.md").read_text()) for s in ("clean25", "val25")}

    sites = []
    for m in re.finditer(r"^\| `(\d\d)-([\w-]+)` \| `(\w+)` \|(.+)\|$", full, re.M):
        num, slug, expected, cells = m.groups()
        results = [c.strip().startswith("PASS") for c in cells.split("|")]
        sites.append({"num": int(num), "siteId": f"{num}-{slug}", "expected": expected, "pass": results})

    versions = []
    for v in ("v0", "v1", "v2", "v3", "v4"):
        row = dict(stages[v])
        row["lesson"] = LESSONS[v]
        row["devTrusted"] = splits["clean25"][v]["trusted"]
        row["valTrusted"] = splits["val25"][v]["trusted"]
        versions.append(row)

    assert len(sites) == 50, len(sites)
    for i, v in enumerate(versions):
        assert sum(s["pass"][i] for s in sites) == v["trusted"], (v["id"], "per-site sum mismatch")

    OUT.write_text(json.dumps({"versions": versions, "sites": sites}, indent=2))
    for v in versions:
        print(v)


if __name__ == "__main__":
    main()
