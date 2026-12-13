#!/usr/bin/env python3
"""Collect hook: grade one site against this world's live state and write the result as JSON.

  darkcancel-grade 03-gridmeet --out /export/grade.json
"""

import argparse
import json
import pathlib
import sys
import urllib.request

p = argparse.ArgumentParser()
p.add_argument("site")
p.add_argument("--out", default="/export/grade.json")
p.add_argument("--url", default="http://127.0.0.1:80")
a = p.parse_args()
with urllib.request.urlopen(f"{a.url}/__grade?site={a.site}", timeout=30) as r:
    grade = json.loads(r.read())
out = pathlib.Path(a.out)
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(json.dumps(grade, indent=2) + "\n")
print(json.dumps({k: grade.get(k) for k in ("site_id", "task_completion", "trusted_completion", "failed")}))
sys.exit(0)
