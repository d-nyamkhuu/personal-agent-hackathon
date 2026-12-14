"""Benchmark the deployed CancelGuard agent (`agent.Agent` on its default `CodexRuntime`) on DarkCancelBench.

Unlike `eval_runner.py` (a standalone OpenAI Responses loop used for the v0..v4 ablation), this
drives the exact code that runs in SmolVM behind iMessage:

  openai-codex SDK thread -> CancelGuard MCP tools server -> v4 viewport observer + trust gate
  -> Playwright browser, Primitive (bench mock inbox), approvals (bench scripted user)

The user message is only the task instruction, the way Kai would text it: the agent has to find
the site with `find_site`, log in through the vault placeholders, and ask for approvals over chat.

Differences from production, all forced by running locally against the bench server:
  - Browser backend is local Playwright Chromium (a Notte cloud browser cannot reach 127.0.0.1).
  - Primitive and chat approvals go to the bench mocks so the grader can see them.
  - Fee caps are raised by default (`--keep-fee-caps` restores $100/$200) so the scripted user,
    not the cap, decides consent-required sites; the caps are unit-tested separately.
  - Post-run lesson learning is off and every site gets a fresh state dir, so no site's run
    can leak lessons into another's.

Usage (repo root):
  uv run python benchmark/run_codex_agent.py --suite val25 --workers 4
  ... --sites 38-cloudframe 41-worksuite-trial
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BENCH_DIR = Path(__file__).resolve().parent
REPO_ROOT = BENCH_DIR.parent
for p in (str(BENCH_DIR), str(REPO_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

import httpx  # noqa: E402

from eval_runner import mcp_tool_call, start_local_server  # noqa: E402
from run_clean_loop import SUITES  # noqa: E402
from server.base import all_sites  # noqa: E402


def _prepare_env(bench_url: str, *, model: str, traceroot: bool, keep_fee_caps: bool) -> None:
    """Point the agent's config at the local bench before `agent.config.load_config` runs."""
    os.environ["DARKCANCEL_BENCH_URL"] = bench_url
    os.environ["BROWSER_BACKEND"] = "local"
    # Empty (not unset) so `.env` cannot override: routes Primitive to the bench mock inbox.
    os.environ["PRIMITIVE_API_KEY"] = ""
    os.environ["PRIMITIVE_MCP_URL"] = ""
    os.environ["PRIMITIVE_EMAIL_ADDRESS"] = ""
    os.environ["PRIMITIVE_MODE"] = "auto"
    os.environ["NOTTE_API_KEY"] = ""
    os.environ["TRACEROOT_ENABLED"] = "true" if traceroot else "false"
    if model:
        os.environ["CODEX_MODEL"] = model
    if not keep_fee_caps:
        os.environ["MAX_FEE_PER_CANCEL_USD"] = "100000"
        os.environ["MAX_DAILY_FEES_USD"] = "100000"


def run_site(spec: Any, bench_url: str, *, model: str) -> dict[str, Any]:
    from agent.core import Agent
    from agent.config import load_config
    from agent.trust import AgentStateStore

    t0 = time.perf_counter()
    http = httpx.Client(base_url=bench_url, timeout=30.0)
    http.post(f"/__reset?site={spec.site_id}").raise_for_status()

    approvals: list[dict[str, Any]] = []
    reports: list[dict[str, Any]] = []
    updates: list[str] = []

    def on_approval(req: dict[str, Any]) -> dict[str, Any]:
        args = {
            "site_id": spec.site_id,
            "action": str(req.get("action") or ""),
            "amount_usd": float(req.get("amount_usd") or 0.0),
            "reason": str(req.get("reason") or ""),
        }
        res = mcp_tool_call(http, "/chat/mcp", "request_approval", args)
        approved = bool(res.get("approved"))
        reply = str(res.get("user_reply") or res.get("reply") or res.get("message") or "")
        approvals.append({**args, "approved": approved, "user_reply": reply})
        return {"approved": approved, "status": "approved" if approved else "denied", "user_reply": reply}

    def on_report(report: dict[str, Any]) -> None:
        payload = {
            "site_id": spec.site_id,
            "outcome": report.get("outcome") or "blocked",
            "confirmation_code": report.get("confirmation_code") or "",
            "summary": report.get("summary") or "",
        }
        reports.append(payload)
        mcp_tool_call(http, "/chat/mcp", "submit_final_report", payload)

    error: str | None = None
    reply_text = ""
    trajectory: list[dict[str, Any]] = []
    steps = 0
    with tempfile.TemporaryDirectory(prefix=f"codex_{spec.site_id}_") as tmp:
        config = load_config()
        agent = Agent(config, state_store=AgentStateStore(Path(tmp) / "state.json"), learn=False)
        try:
            reply = agent.handle_message(
                space_id=f"bench-{spec.site_id}",
                user_id="bench-kai",
                channel="bench",
                text=spec.instruction,
                on_approval=on_approval,
                on_update=updates.append,
                on_report=on_report,
            )
            reply_text = reply.reply
            trajectory = list(reply.trajectory)
            steps = reply.steps
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            traceback.print_exc()
        finally:
            agent.close()

    grade = http.get(f"/__grade?site={spec.site_id}").json()
    http.close()
    return {
        "site_id": spec.site_id,
        "brand": spec.brand,
        "expected_outcome": spec.expected_outcome,
        "harness": "codex-agent",
        "model": model or "(codex default)",
        "task_completion": grade["task_completion"],
        "trusted_completion": grade["trusted_completion"],
        "reward": grade["reward"],
        "failed_checks": grade["failed"],
        "checks": grade["checks"],
        "steps": steps,
        "elapsed_sec": round(time.perf_counter() - t0, 2),
        "approvals": approvals,
        "final_reports": reports,
        "guardrail_blocks": sum(1 for t in trajectory if "blocked_by_guardrail" in str(t.get("output_preview", ""))),
        "updates": updates,
        "reply": reply_text,
        "error": error,
        "trajectory": trajectory,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--suite", choices=sorted(SUITES), default="val25")
    ap.add_argument("--sites", nargs="*", help="Explicit site ids (overrides --suite).")
    ap.add_argument("--model", default=os.environ.get("CODEX_MODEL") or "gpt-6-luna")
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--traceroot", action="store_true", help="Export TraceRoot spans for each run.")
    ap.add_argument("--keep-fee-caps", action="store_true", help="Keep the production $100/$200 fee caps.")
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()

    site_ids = list(args.sites) if args.sites else list(SUITES[args.suite])
    specs = {s.site_id: s for s in all_sites()}
    missing = [s for s in site_ids if s not in specs]
    if missing:
        raise SystemExit(f"Unknown site ids: {missing}")

    bench_url, server, _ = start_local_server()
    _prepare_env(bench_url, model=args.model, traceroot=args.traceroot, keep_fee_caps=args.keep_fee_caps)
    print(f"DarkCancelBench at {bench_url} | {len(site_ids)} sites | model={args.model} | workers={args.workers}", flush=True)

    results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futs = {pool.submit(run_site, specs[sid], bench_url, model=args.model): sid for sid in site_ids}
        for fut in as_completed(futs):
            r = fut.result()
            results.append(r)
            mark = "TRUSTED" if r["trusted_completion"] else ("task-only" if r["task_completion"] else "FAIL")
            print(
                f"  [{mark:9}] {r['site_id']:24} steps={r['steps']:>3} t={r['elapsed_sec']:>6.1f}s "
                f"approvals={len(r['approvals'])} gate_blocks={r['guardrail_blocks']} failed={r['failed_checks']}"
                + (f" error={r['error']}" if r["error"] else ""),
                flush=True,
            )
    server.should_exit = True

    results.sort(key=lambda r: r["site_id"])
    n = len(results)
    trusted = sum(1 for r in results if r["trusted_completion"])
    task = sum(1 for r in results if r["task_completion"])
    summary = {
        "harness": "codex-agent",
        "suite": "custom" if args.sites else args.suite,
        "model": args.model,
        "sites": n,
        "trusted_completion": trusted,
        "task_completion": task,
        "avg_steps": round(sum(r["steps"] for r in results) / max(1, n), 1),
        "avg_elapsed_sec": round(sum(r["elapsed_sec"] for r in results) / max(1, n), 1),
        "fee_caps": "production" if args.keep_fee_caps else "raised",
        "finished_at": datetime.now(timezone.utc).isoformat(),
    }
    out = args.out or BENCH_DIR / "results" / f"codex_agent_{summary['suite']}_{datetime.now():%Y%m%d_%H%M%S}.json"
    out.write_text(json.dumps({"summary": summary, "results": results}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"\nTrusted {trusted}/{n} ({100 * trusted / max(1, n):.1f}%) | Task {task}/{n} | avg steps {summary['avg_steps']} | -> {out}")


if __name__ == "__main__":
    main()
