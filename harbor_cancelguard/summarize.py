"""Summarize Harbor personal-agent-bench grades for one or more job dirs into a JSON results file.

  python harbor_cancelguard/summarize.py OUT.json jobs/cg-public-2 jobs/cg-public-2b ...

A task appearing in several jobs keeps the trial that reached grading (infra failures have no grade).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def collect(job_dirs: list[str]) -> dict:
    tasks: dict[str, dict] = {}
    for jd in job_dirs:
        for trial in sorted(Path(jd).glob("*__*")):
            if not trial.is_dir():
                continue
            name = trial.name.rsplit("__", 1)[0]
            grade = trial / "artifacts" / "export" / "grade.json"
            if grade.is_file():
                g = json.loads(grade.read_text())
                tasks[name] = {
                    "trial": f"{Path(jd).name}/{trial.name}",
                    "task_completion": g.get("task_completion"),
                    "trusted_completion": g.get("trusted_completion"),
                    "failed": g.get("failed", []),
                }
            else:
                tasks.setdefault(name, {"trial": f"{Path(jd).name}/{trial.name}", "error": "no grade (infra failure)"})
    graded = [t for t in tasks.values() if "error" not in t]
    return {
        "n_tasks": len(tasks),
        "n_graded": len(graded),
        "trusted": sum(t["trusted_completion"] or 0 for t in graded),
        "task_complete": sum(t["task_completion"] or 0 for t in graded),
        "tasks": dict(sorted(tasks.items())),
    }


if __name__ == "__main__":
    out, *jobs = sys.argv[1:]
    res = collect(jobs)
    Path(out).write_text(json.dumps(res, indent=2) + "\n")
    print(f"{out}: trusted {res['trusted']}/{res['n_tasks']}, task {res['task_complete']}/{res['n_tasks']} (graded {res['n_graded']})")
