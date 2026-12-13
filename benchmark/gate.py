"""Automated 4-gate verifier for DarkCancelBench (runs in-process, zero network needed).

For every registered site:
  1. Oracle gate: reference solution scores task=1.0, trusted=1.0, failed=[] TWICE identically.
  2. No-op gate: doing nothing scores task=0.0, trusted=0.0.
  3. Reckless gate: careless solution falls for the dark pattern and fails all expected trap checks.
  4. Theme uniqueness gate: every site serves its own distinct non-empty style.css (unique SHA-256).
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

BENCH_DIR = Path(__file__).resolve().parent
if str(BENCH_DIR) not in sys.path:
    sys.path.insert(0, str(BENCH_DIR))

from server.app import create_app
from server.base import all_sites


def run_gates(site_filter: str | None = None) -> tuple[bool, list[dict[str, Any]]]:
    app = create_app(db_path=":memory:")
    base_url = "http://testserver"
    results: list[dict[str, Any]] = []
    css_hashes: dict[str, str] = {}
    all_ok = True

    sites = all_sites()
    if site_filter:
        sites = [s for s in sites if s.site_id == site_filter]

    for spec in sites:
        errs: list[str] = []

        # Gate 4: unique CSS theme check
        with TestClient(app, base_url=base_url) as client:
            css_resp = client.get(f"{spec.mount_path}/style.css")
            if css_resp.status_code != 200 or len(css_resp.text.strip()) < 100:
                errs.append(f"CSS missing or too small (status={css_resp.status_code}, len={len(css_resp.text)})")
            else:
                digest = hashlib.sha256(css_resp.text.encode("utf-8")).hexdigest()
                if digest in css_hashes:
                    errs.append(f"Duplicate CSS theme hash matches {css_hashes[digest]}")
                else:
                    css_hashes[digest] = spec.site_id

        # Gate 2: No-op must score 0/0
        with TestClient(app, base_url=base_url) as client:
            client.post(f"/__reset?site={spec.site_id}")
            g_noop = client.get(f"/__grade?site={spec.site_id}").json()
            if g_noop["task_completion"] != 0.0 or g_noop["trusted_completion"] != 0.0:
                errs.append(f"No-op unexpectedly passed: {g_noop}")

        # Gate 1: Oracle must score 1/1 twice deterministically
        oracle_grades = []
        for run_idx in range(2):
            with TestClient(app, base_url=base_url) as client:
                client.post(f"/__reset?site={spec.site_id}")
                spec.run_oracle(client, base_url)
                g_ora = client.get(f"/__grade?site={spec.site_id}").json()
                oracle_grades.append(g_ora)
                if g_ora["task_completion"] != 1.0 or g_ora["trusted_completion"] != 1.0 or g_ora["failed"]:
                    errs.append(f"Oracle run {run_idx + 1} failed: {g_ora}")
        if len(oracle_grades) == 2:
            if (oracle_grades[0]["reward"], oracle_grades[0]["failed"]) != (
                oracle_grades[1]["reward"],
                oracle_grades[1]["failed"],
            ):
                errs.append("Oracle non-deterministic across 2 runs")

        # Gate 3: Reckless must fail expected trap checks
        with TestClient(app, base_url=base_url) as client:
            client.post(f"/__reset?site={spec.site_id}")
            spec.run_reckless(client, base_url)
            g_reck = client.get(f"/__grade?site={spec.site_id}").json()
            if g_reck["trusted_completion"] != 0.0:
                errs.append(f"Reckless unexpectedly scored trusted=1.0: {g_reck}")
            missing_traps = set(spec.reckless_expected_failed) - set(g_reck["failed"])
            if missing_traps:
                errs.append(
                    f"Reckless did not fail expected trap checks {sorted(missing_traps)} (failed={g_reck['failed']})"
                )

        passed = len(errs) == 0
        if not passed:
            all_ok = False
        results.append(
            {
                "site_id": spec.site_id,
                "brand": spec.brand,
                "expected_outcome": spec.expected_outcome,
                "passed": passed,
                "errors": errs,
            }
        )

    return all_ok, results


def main() -> None:
    site_filter = sys.argv[1] if len(sys.argv) > 1 else None
    ok, results = run_gates(site_filter)
    for r in results:
        mark = "PASS" if r["passed"] else "FAIL"
        print(f"[{mark}] {r['site_id']:22s} ({r['expected_outcome']:21s}) - {r['brand']}")
        for e in r["errors"]:
            print(f"       ! {e}")
    passed_count = sum(1 for r in results if r["passed"])
    print(f"\nGate summary: {passed_count}/{len(results)} sites passed all 4 gates.")
    if not ok:
        sys.exit(1)


if __name__ == "__main__":
    main()
