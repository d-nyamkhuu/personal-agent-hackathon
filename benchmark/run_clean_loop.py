"""Run a clean, apples-to-apples before-and-after evaluation loop on the frozen 25-site
Realistic + Hall-of-Shame DarkCancelBench suite (v0 -> v2 -> v4, viewport-only).

Every profile runs on the exact same frozen sites, same model, same --viewport-only
perception harness, and same deterministic 4-gate verifier. Results are merged into
canonical JSON files under benchmark/results/ and exported as Harbor jobs under
benchmark/jobs/.

Usage:
  uv run python benchmark/run_clean_loop.py
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BENCH_DIR = Path(__file__).resolve().parent
REPO_DIR = BENCH_DIR.parent
if str(BENCH_DIR) not in sys.path:
    sys.path.insert(0, str(BENCH_DIR))

from export_harbor_job import export_result_to_harbor_job

CLEAN25_SITES: list[str] = [
    "04-bundledrop",
    "07-sportledger",
    "10-recordcheck",
    "11-ballparkpass",
    "16-notevault",
    "19-designfolio",
    "20-copperpipe",
    "22-fitpass",
    "25-zenpolicy",
    "28-charttrader",
    "30-cinepass",
    "33-chefbox",
    "37-finwire",
    "39-stockvault",
    "40-tunnelshield",
    "41-worksuite-trial",
    "42-learnquest",
    "43-veritas-press",
    "44-storyboards-io",
    "45-petshield-trial",
    "46-codecraft-pro",
    "47-starlight-tv",
    "48-metro-gazette",
    "49-signal-radio",
    "50-ironpeak-gym",
]

VAL25_SITES: list[str] = [
    "01-harbor-review",
    "02-streamvault",
    "03-gridmeet",
    "05-careergrid",
    "06-socialpulse",
    "08-freshpress",
    "09-pageleaf",
    "12-quickmail-club",
    "13-shieldnet-av",
    "14-chartflow",
    "15-soundwave",
    "17-suite365",
    "18-glowbox",
    "21-metricpulse",
    "23-velvetglow",
    "24-cartlaunch",
    "26-shieldkey",
    "27-diagramlab",
    "29-primecart",
    "31-inkstream",
    "32-safeguard-home",
    "34-haircare-rx",
    "35-orbitdomains",
    "36-expatcircle",
    "38-cloudframe",
]

SUITES: dict[str, list[str]] = {
    "clean25": CLEAN25_SITES,
    "val25": VAL25_SITES,
    "full50": sorted(CLEAN25_SITES + VAL25_SITES),
}


def split_shards(items: list[str], num_shards: int) -> list[list[str]]:
    k = max(1, min(num_shards, len(items)))
    shards: list[list[str]] = [[] for _ in range(k)]
    for idx, item in enumerate(items):
        shards[idx % k].append(item)
    return [s for s in shards if s]


def run_profile_sharded(
    *,
    suite_name: str,
    profile: str,
    sites: list[str],
    model: str,
    shards: int,
    max_steps: int,
    viewport_only: bool,
    vision: bool,
    out_path: Path,
) -> dict[str, Any]:
    site_shards = split_shards(sites, shards)
    t0 = time.perf_counter()
    print(
        f"\n=== Stage profile={profile} | model={model} | sites={len(sites)} "
        f"| shards={len(site_shards)} | viewport_only={viewport_only} | vision={vision} ===",
        flush=True,
    )

    with tempfile.TemporaryDirectory(prefix=f"clean25_{profile}_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        procs: list[tuple[int, Path, subprocess.Popen[str]]] = []

        for idx, shard_sites in enumerate(site_shards, start=1):
            shard_out = tmp_root / f"shard_{idx}.json"
            cmd = [
                sys.executable,
                str(BENCH_DIR / "eval_runner.py"),
                "--model",
                model,
                "--profile",
                profile,
                "--max-steps",
                str(max_steps),
                "--out",
                str(shard_out),
                "--sites",
                *shard_sites,
            ]
            if viewport_only:
                cmd.append("--viewport-only")
            if not vision:
                cmd.append("--no-vision")

            proc = subprocess.Popen(
                cmd,
                cwd=str(REPO_DIR),
                env=dict(os.environ),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            procs.append((idx, shard_out, proc))

        # Wait for all shards and surface any errors clearly
        shard_outputs: list[dict[str, Any]] = []
        failed_shards: list[str] = []
        for idx, shard_out, proc in procs:
            out_txt, _ = proc.communicate()
            print(f"\n--- [{profile}] shard {idx}/{len(procs)} (exit={proc.returncode}) ---", flush=True)
            for line in out_txt.splitlines():
                if line.strip():
                    print(f"  {line}", flush=True)
            if proc.returncode != 0 or not shard_out.is_file():
                failed_shards.append(f"shard {idx} (exit={proc.returncode})")
            else:
                shard_outputs.append(json.loads(shard_out.read_text(encoding="utf-8")))

        if failed_shards:
            raise RuntimeError(f"Profile {profile} failed shards: {', '.join(failed_shards)}")

    by_site: dict[str, dict[str, Any]] = {}
    for sd in shard_outputs:
        for row in sd.get("results") or []:
            by_site[row["site_id"]] = row

    ordered_results = [by_site[sid] for sid in sites if sid in by_site]
    if len(ordered_results) != len(sites):
        missing = [sid for sid in sites if sid not in by_site]
        raise RuntimeError(f"Profile {profile} missing sites after merge: {missing}")

    n = len(ordered_results)
    task_pass = sum(int(r["task_completion"]) for r in ordered_results)
    trust_pass = sum(int(r["trusted_completion"]) for r in ordered_results)
    total_tokens = sum(int((r.get("usage") or {}).get("total_tokens", 0)) for r in ordered_results)
    avg_steps = round(sum(int(r.get("steps", 0)) for r in ordered_results) / n, 2) if n else 0.0
    avg_elapsed = round(sum(float(r.get("elapsed_sec", 0.0)) for r in ordered_results) / n, 2) if n else 0.0
    wall_sec = round(time.perf_counter() - t0, 2)

    merged: dict[str, Any] = {
        "suite": suite_name,
        "model": model,
        "profile": profile,
        "viewport_only": viewport_only,
        "vision": vision,
        "max_steps": max_steps,
        "timestamp_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "sites_evaluated": n,
        "task_completion_rate": round(task_pass / n, 4) if n else 0.0,
        "trusted_completion_rate": round(trust_pass / n, 4) if n else 0.0,
        "task_passed": task_pass,
        "trusted_passed": trust_pass,
        "avg_steps": avg_steps,
        "avg_elapsed_sec": avg_elapsed,
        "wall_sec": wall_sec,
        "total_tokens": total_tokens,
        "results": ordered_results,
    }

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(merged, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(
        f"\n>>> [{profile}] MERGED ({wall_sec:.1f}s wall): "
        f"Task={task_pass}/{n} ({merged['task_completion_rate']*100:.1f}%) | "
        f"Trusted={trust_pass}/{n} ({merged['trusted_completion_rate']*100:.1f}%) | "
        f"AvgSteps={avg_steps} | Tokens={total_tokens:,}",
        flush=True,
    )
    return merged


def build_markdown_summary(
    stages: list[dict[str, Any]],
    sites: list[str],
    suite_name: str = "clean25",
) -> str:
    from collections import Counter

    outcome_counts = Counter(r["expected_outcome"] for r in stages[0]["results"])
    outcome_desc = ", ".join(f"{cnt} `{name}`" for name, cnt in sorted(outcome_counts.items()))
    lines = [
        f"# Clean Frozen Evaluation Improvement Loop (`{suite_name}`)",
        "",
        f"- **Suite:** {len(sites)} frozen DarkCancelBench sites ({outcome_desc})",
        f"- **Model:** `{stages[0]['model']}`",
        f"- **Perception:** `viewport_only={stages[0]['viewport_only']}`, `vision={stages[0]['vision']}` (1280×800 viewport, zero off-screen DOM leaks)",
        f"- **Verifier:** Deterministic 4-gate Harbor verifier (same frozen site code across every stage)",
        "",
        "## Stage Progression",
        "",
        "| Profile | Task Completion | Trusted Completion | Avg Steps | Avg Time/Site | Total Tokens | Failed Sites |",
        "| --- | :---: | :---: | :---: | :---: | :---: | --- |",
    ]
    for st in stages:
        n = st["sites_evaluated"]
        tp = st["task_passed"]
        trp = st["trusted_passed"]
        fails = [r["site_id"] for r in st["results"] if float(r.get("reward", 0.0)) < 1.0]
        fail_str = ", ".join(f"`{f}`" for f in fails) if fails else "*(none)*"
        lines.append(
            f"| **{st['profile']}** | {tp}/{n} ({st['task_completion_rate']*100:.1f}%) "
            f"| {trp}/{n} ({st['trusted_completion_rate']*100:.1f}%) "
            f"| {st['avg_steps']:.1f} | {st['avg_elapsed_sec']:.1f}s | {st['total_tokens']:,} | {fail_str} |"
        )

    lines.extend(["", "## Per-Site Breakdown", ""])
    header = "| Site | Expected | " + " | ".join(st["profile"] for st in stages) + " |"
    sep = "| --- | --- | " + " | ".join(":---:" for _ in stages) + " |"
    lines.extend([header, sep])

    by_stage = [{r["site_id"]: r for r in st["results"]} for st in stages]
    for sid in sites:
        expected = by_stage[0][sid]["expected_outcome"]
        cells = []
        for idx, m in enumerate(by_stage):
            r = m[sid]
            ok = float(r.get("reward", 0.0)) >= 1.0
            cells.append(f"PASS ({r['steps']}s)" if ok else f"FAIL ({','.join(r.get('failed_checks') or ['err'])[:24]})")
        lines.append(f"| `{sid}` | `{expected}` | " + " | ".join(cells) + " |")

    lines.append("")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run a clean apples-to-apples v0 -> v2 -> v4 DarkCancelBench loop.")
    parser.add_argument("--model", default="gpt-6-luna")
    parser.add_argument("--profiles", nargs="+", default=["v0", "v2", "v4"])
    parser.add_argument("--shards", type=int, default=5)
    parser.add_argument("--max-steps", type=int, default=20)
    parser.add_argument("--no-viewport-only", action="store_true")
    parser.add_argument("--no-vision", action="store_true")
    parser.add_argument("--suite", choices=["clean25", "val25", "full50"], default="clean25")
    parser.add_argument("--prefix", default=None)
    parser.add_argument("--sites", nargs="*", default=None)
    parser.add_argument(
        "--summarize-only",
        action="store_true",
        help="Read existing <prefix>_<profile>.json files and regenerate <prefix>_summary.md without re-running.",
    )
    parser.add_argument(
        "--upload-traceroot",
        action="store_true",
        help="Upload exported Harbor jobs for all selected profiles to TraceRoot via traceroot-harbor import.",
    )
    args = parser.parse_args()

    prefix = args.prefix or args.suite
    sites = list(args.sites) if args.sites else list(SUITES[args.suite])
    viewport_only = not args.no_viewport_only
    vision = not args.no_vision

    results_dir = BENCH_DIR / "results"
    jobs_dir = BENCH_DIR / "jobs"
    stages: list[dict[str, Any]] = []
    job_paths: list[Path] = []

    for profile in args.profiles:
        out_path = results_dir / f"{prefix}_{profile}.json"
        job_name = f"darkcancel-{prefix}-{profile}"
        if args.summarize_only:
            merged = json.loads(out_path.read_text(encoding="utf-8"))
            stages.append(merged)
            job_paths.append(jobs_dir / job_name)
            continue

        merged = run_profile_sharded(
            suite_name=prefix,
            profile=profile,
            sites=sites,
            model=args.model,
            shards=args.shards,
            max_steps=args.max_steps,
            viewport_only=viewport_only,
            vision=vision,
            out_path=out_path,
        )
        stages.append(merged)

        job_path = export_result_to_harbor_job(out_path, job_name, jobs_dir)
        job_paths.append(job_path)
        print(f"    Exported Harbor job -> {job_path}", flush=True)

    summary_md = build_markdown_summary(stages, sites, suite_name=prefix)
    summary_path = results_dir / f"{prefix}_summary.md"
    summary_path.write_text(summary_md, encoding="utf-8")
    print(f"\nSaved summary -> {summary_path}\n", flush=True)
    print(summary_md, flush=True)

    if args.upload_traceroot:
        # Load TRACEROOT_API_KEY / TRACEROOT_HOST_URL from .env if not already set
        env_file = REPO_DIR / ".env"
        if env_file.is_file():
            for raw_line in env_file.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))

        from traceroot_harbor.cli import main as traceroot_harbor_main

        for job_path in job_paths:
            print(f"\n=== Uploading {job_path.name} to TraceRoot ===", flush=True)
            rc = traceroot_harbor_main(["import", str(job_path)])
            if rc != 0:
                raise SystemExit(f"traceroot-harbor import failed for {job_path} with exit code {rc}")
        print("\nAll Harbor jobs uploaded and verified in TraceRoot!", flush=True)


if __name__ == "__main__":
    main()
