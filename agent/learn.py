"""Self-improving trace learner (reads TraceRoot trace or local trajectory after each run).

Inspired by the hackathon boilerplate's `lib/agent/learn.ts`: after each cancellation run,
fetches the full trace from TraceRoot (when configured, else uses the local step trajectory),
distills up to 3 new concrete lessons for that site, and stores them in `AgentStateStore`
so subsequent runs get smarter and faster automatically.
"""

from __future__ import annotations

import json
import logging
import urllib.request
from typing import Any, Callable

from .config import LLMConfig, TracingConfig
from .tracing import fetch_trace
from .trust import AgentStateStore

logger = logging.getLogger("agent.learn")


def _extract_response_text(resp: dict[str, Any]) -> str:
    if isinstance(resp.get("output_text"), str) and resp["output_text"].strip():
        return resp["output_text"].strip()
    chunks: list[str] = []
    for item in resp.get("output") or []:
        if item.get("type") == "message":
            for c in item.get("content") or []:
                if isinstance(c, dict) and c.get("text"):
                    chunks.append(str(c["text"]))
    return "\n".join(chunks).strip()


Complete = Callable[[str, str], str]
"""`complete(instructions, prompt) -> text`: one model call. Swap it to learn with another provider."""


def openai_complete(llm_config: LLMConfig) -> Complete:
    """Default `Complete`: the OpenAI Responses API (`llm_config.model`)."""

    def complete(instructions: str, prompt: str) -> str:
        payload = {
            "model": llm_config.model,
            "instructions": instructions,
            "input": [{"role": "user", "content": prompt}],
        }
        req = urllib.request.Request(
            f"{llm_config.base_url.rstrip('/')}/responses",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {llm_config.api_key}",
                "Content-Type": "application/json",
            },
        )
        with urllib.request.urlopen(req, timeout=45) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        return _extract_response_text(body)

    return complete


def learn_from_run(
    *,
    site_id: str,
    run_result: dict[str, Any],
    llm_config: LLMConfig,
    tracing_config: TracingConfig | None = None,
    state_store: AgentStateStore | None = None,
    complete: Complete | None = None,
) -> list[str]:
    """Distill up to 3 new site-specific lessons from the run trace and persist them."""
    store = state_store or AgentStateStore()
    if complete is None:
        if not llm_config.is_configured:
            return []
        complete = openai_complete(llm_config)

    trace_id = run_result.get("trace_id")
    trace_data = None
    if trace_id and tracing_config and tracing_config.is_configured:
        trace_data = fetch_trace(str(trace_id))

    evidence = trace_data or {
        "site_id": site_id,
        "outcome": run_result.get("outcome"),
        "summary": run_result.get("summary"),
        "error": run_result.get("error"),
        "steps": run_result.get("trajectory") or [],
    }
    evidence_json = json.dumps(evidence, ensure_ascii=False)[:24000]
    existing_lessons = store.lessons_for(site_id)

    prompt = (
        f'You are reviewing an autonomous browser agent\'s cancellation run for "{site_id}" '
        f'(outcome: {run_result.get("outcome")}).\n'
        f"Existing site lessons: {json.dumps(existing_lessons, ensure_ascii=False)}\n"
        f"Trace / trajectory:\n{evidence_json}\n\n"
        'Return ONLY a JSON object of the form {"lessons": ["...", "..."]} with up to 3 NEW, short, '
        "concrete lessons that would make the next run faster, safer, or more reliable "
        "(e.g. which drawer to expand, which dark-pattern decoy to skip, or which email OTP to expect). "
        'Skip anything already covered. Return {"lessons": []} if nothing new.'
    )

    try:
        raw_text = complete("You extract concise browser-agent lessons as strict JSON.", prompt)
        # Strip optional markdown code fences
        if raw_text.startswith("```"):
            raw_text = raw_text.strip("`")
            if raw_text.lower().startswith("json"):
                raw_text = raw_text[4:].strip()
        parsed = json.loads(raw_text)
        lessons = parsed.get("lessons") if isinstance(parsed, dict) else []
        if not isinstance(lessons, list):
            return []
        cleaned = [str(item).strip() for item in lessons if str(item).strip()][:3]
        return store.add_lessons(site_id, cleaned, run_id=str(run_result.get("run_id") or ""))
    except Exception as exc:
        logger.debug("learn_from_run skipped (%s)", type(exc).__name__)
        return []
