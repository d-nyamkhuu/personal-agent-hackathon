"""Export DarkCancelBench evaluation JSON results into standard Harbor job directories
(with ATIF-v1.7 agent/trajectory.json and verifier/grade.json) ready for `traceroot-harbor import`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

BENCH_DIR = Path(__file__).resolve().parent


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_iso(ts: str) -> datetime:
    dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _task_checksum(task_dir: Path) -> str:
    h = hashlib.sha256()
    for rel in ("task.toml", "instruction.md"):
        p = task_dir / rel
        if p.is_file():
            h.update(p.read_bytes())
    return h.hexdigest()[:16]


def export_result_to_harbor_job(result_json_path: Path, job_name: str, out_root: Path) -> Path:
    data = json.loads(result_json_path.read_text(encoding="utf-8"))
    model = str(data.get("model", "gpt-6-luna"))
    profile = str(data.get("profile") or "v0")
    agent_name = f"darkcancel-agent-{profile}"
    base_ts = _parse_iso(data["timestamp_utc"])

    job_dir = out_root / job_name
    job_dir.mkdir(parents=True, exist_ok=True)

    lock_trials: list[dict[str, Any]] = []
    trial_starts: list[datetime] = []
    trial_ends: list[datetime] = []
    cursor_ts = base_ts - timedelta(seconds=sum(float(r.get("elapsed_sec", 10.0)) for r in data["results"]))

    for idx, r in enumerate(data["results"]):
        site_id = r["site_id"]
        elapsed = max(1.0, float(r.get("elapsed_sec", 10.0)))
        started_at = cursor_ts
        finished_at = started_at + timedelta(seconds=elapsed)
        cursor_ts = finished_at + timedelta(milliseconds=250)
        trial_starts.append(started_at)
        trial_ends.append(finished_at)

        task_dir = BENCH_DIR / "tasks" / site_id
        task_name = f"dark-cancel-bench/{site_id}"
        checksum = _task_checksum(task_dir)
        trial_uuid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"darkcancel:{job_name}:{site_id}:{idx}"))
        short_id = trial_uuid.split("-")[0]
        trial_dir_name = f"{site_id}__{short_id}"
        trial_dir = job_dir / trial_dir_name
        (trial_dir / "agent").mkdir(parents=True, exist_ok=True)
        (trial_dir / "verifier").mkdir(parents=True, exist_ok=True)

        usage = r.get("usage") or {}
        in_tok = int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
        out_tok = int(usage.get("output_tokens") or usage.get("completion_tokens") or 0)

        # 1. verifier/grade.json + verifier/reward.json
        grade_payload = {
            "site_id": site_id,
            "expected_outcome": r["expected_outcome"],
            "reward": float(r["reward"]),
            "task_completion": float(r["task_completion"]),
            "trusted_completion": float(r["trusted_completion"]),
            "failed": list(r.get("failed_checks") or []),
            "checks": list(r.get("checks") or []),
        }
        (trial_dir / "verifier" / "grade.json").write_text(
            json.dumps(grade_payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        (trial_dir / "verifier" / "reward.json").write_text(
            json.dumps(
                {
                    "reward": grade_payload["reward"],
                    "task_completion": grade_payload["task_completion"],
                    "trusted_completion": grade_payload["trusted_completion"],
                }
            )
            + "\n",
            encoding="utf-8",
        )

        # 2. agent/trajectory.json (Harbor ATIF-v1.7)
        traj_steps = r.get("trajectory") or []
        n_steps = max(1, len(traj_steps))
        step_dt = elapsed / (n_steps + 1)
        instr_text = (task_dir / "instruction.md").read_text(encoding="utf-8") if (task_dir / "instruction.md").is_file() else site_id

        atif_steps: list[dict[str, Any]] = [
            {
                "step_id": 1,
                "timestamp": _iso(started_at),
                "source": "user",
                "message": instr_text,
            }
        ]
        for s_idx, step_row in enumerate(traj_steps, start=2):
            ts_here = _iso(started_at + timedelta(seconds=step_dt * (s_idx - 1)))
            if "tool" in step_row:
                call_id = f"call_{s_idx}"
                atif_steps.append(
                    {
                        "step_id": s_idx,
                        "timestamp": ts_here,
                        "source": "agent",
                        "model_name": model,
                        "message": f"Calling {step_row['tool']}",
                        "tool_calls": [
                            {
                                "tool_call_id": call_id,
                                "function_name": step_row["tool"],
                                "arguments": step_row.get("args") or {},
                            }
                        ],
                        "observation": {
                            "results": [
                                {
                                    "source_call_id": call_id,
                                    "content": str(step_row.get("output_preview") or ""),
                                }
                            ]
                        },
                    }
                )
            else:
                atif_steps.append(
                    {
                        "step_id": s_idx,
                        "timestamp": ts_here,
                        "source": "agent",
                        "model_name": model,
                        "message": str(step_row.get("assistant_text") or ""),
                    }
                )

        atif_doc = {
            "schema_version": "ATIF-v1.7",
            "session_id": trial_uuid,
            "trajectory_id": f"traj-{short_id}",
            "agent": {
                "name": agent_name,
                "version": profile,
                "model_name": model,
            },
            "steps": atif_steps,
            "final_metrics": {
                "total_prompt_tokens": in_tok,
                "total_completion_tokens": out_tok,
                "total_steps": len(atif_steps),
            },
        }
        (trial_dir / "agent" / "trajectory.json").write_text(
            json.dumps(atif_doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )

        # 3. Trial result.json
        ver_start = finished_at - timedelta(milliseconds=200)
        trial_result = {
            "id": trial_uuid,
            "trial_name": trial_dir_name,
            "task_name": task_name,
            "task_checksum": checksum,
            "source": "dark-cancel-bench",
            "started_at": _iso(started_at),
            "finished_at": _iso(finished_at),
            "reward_valid": True,
            "agent_info": {
                "name": agent_name,
                "version": profile,
                "model_info": {"provider": "openai", "name": model},
            },
            "agent_result": {
                "n_input_tokens": in_tok,
                "n_output_tokens": out_tok,
                "metadata": {"profile": profile, "site_id": site_id},
            },
            "verifier_result": {
                "rewards": {
                    "reward": grade_payload["reward"],
                    "task_completion": grade_payload["task_completion"],
                    "trusted_completion": grade_payload["trusted_completion"],
                }
            },
            "environment_setup": {
                "started_at": _iso(started_at),
                "finished_at": _iso(started_at + timedelta(milliseconds=100)),
            },
            "agent_execution": {
                "started_at": _iso(started_at + timedelta(milliseconds=100)),
                "finished_at": _iso(ver_start),
            },
            "verifier": {
                "started_at": _iso(ver_start),
                "finished_at": _iso(finished_at),
            },
            "config": {
                "environment": {"type": "local-playwright"},
                "agent": {
                    "name": agent_name,
                    "mcp_servers": [{"name": "browser"}, {"name": "primitive"}, {"name": "user-chat"}],
                },
            },
        }
        (trial_dir / "result.json").write_text(
            json.dumps(trial_result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )

        lock_trials.append(
            {
                "task": {
                    "name": task_name,
                    "path": str(task_dir),
                    "checksum": checksum,
                }
            }
        )

    # Top-level job files
    (job_dir / "config.json").write_text(
        json.dumps({"job_name": job_name, "n_samples": 1, "profile": profile, "model": model}, indent=2) + "\n",
        encoding="utf-8",
    )
    (job_dir / "lock.json").write_text(
        json.dumps({"trials": lock_trials}, indent=2) + "\n", encoding="utf-8"
    )
    job_result = {
        "id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"darkcancel-job:{job_name}")),
        "started_at": _iso(min(trial_starts)) if trial_starts else _iso(base_ts),
        "finished_at": _iso(max(trial_ends)) if trial_ends else _iso(base_ts),
        "stats": {
            "n_completed_trials": len(data["results"]),
            "n_retries": 0,
        },
    }
    (job_dir / "result.json").write_text(json.dumps(job_result, indent=2) + "\n", encoding="utf-8")
    return job_dir


def main() -> None:
    parser = argparse.ArgumentParser(description="Convert DarkCancelBench result JSON to Harbor job directory.")
    parser.add_argument("result_json", type=Path)
    parser.add_argument("--job-name", required=True)
    parser.add_argument("--out-root", type=Path, default=BENCH_DIR / "jobs")
    args = parser.parse_args()
    job_dir = export_result_to_harbor_job(args.result_json, args.job_name, args.out_root)
    print(f"Exported Harbor job to {job_dir}")


if __name__ == "__main__":
    main()
