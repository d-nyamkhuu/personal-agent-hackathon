"""The CancelGuard agent: one conversation thread per chat space, run by a pluggable `AgentRuntime`.

Starts `CancelGuardToolsServer` (the MCP server holding every tool and safety check), hands its URL
to the runtime (`CodexRuntime` by default), keeps thread ids and session links per space, traces each
turn, and distills post-run site lessons.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable

from .catalog import write_sites_index
from .config import AgentConfig
from .learn import Complete, learn_from_run
from .playbook import build_developer_instructions
from .runtime import AgentRuntime
from .tools import ApprovalHandler, CancelGuardToolsServer, LoginHandler, TurnContext, UpdateHandler
from .tracing import (
    build_session_url,
    build_trace_url,
    capture_trace_context,
    get_current_trace_id,
    observe_span,
    update_span,
    update_trace,
    using_trace_attributes,
)
from .trust import AgentStateStore

logger = logging.getLogger("agent.core")

@dataclass(frozen=True)
class TurnReply:
    reply: str
    thread_id: str
    session_id: str
    site_id: str
    did_browser_task: bool
    steps: int
    elapsed_sec: float
    notte_url: str = ""
    trace_url: str | None = None
    session_url: str | None = None
    new_lessons: tuple[str, ...] = ()
    trajectory: tuple[dict[str, Any], ...] = ()


class Agent:
    """CancelGuard's conversation loop over an `AgentRuntime` (Codex by default)."""

    def __init__(
        self,
        config: AgentConfig,
        *,
        state_store: AgentStateStore | None = None,
        tools_server: CancelGuardToolsServer | None = None,
        runtime: AgentRuntime | None = None,
        learn: bool = True,
        instructions: str | None = None,
        complete: Complete | None = None,
    ) -> None:
        self.config = config
        self.learn = learn
        self._complete = complete
        self._instructions_override = instructions
        self.state_store = state_store or AgentStateStore()
        self._data_dir = self.state_store.path.parent
        self._threads_file = self._data_dir / "threads.json"

        self._owns_tools = tools_server is None
        self._tools = tools_server or CancelGuardToolsServer(config, state_store=self.state_store)
        self._owns_runtime = runtime is None
        if runtime is None:
            from .codex_runtime import CodexRuntime

            runtime = CodexRuntime(config)
        self.runtime: AgentRuntime = runtime
        self._started = False
        self._lock = threading.Lock()

    def _load_threads(self) -> dict[str, dict[str, str]]:
        if not self._threads_file.is_file():
            return {}
        try:
            data = json.loads(self._threads_file.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def _save_threads(self, data: dict[str, dict[str, str]]) -> None:
        self._threads_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._threads_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self._threads_file)

    def reset_thread(self, space_id: str) -> None:
        """Clear the saved thread for `space_id` so the next message starts fresh."""
        with self._lock:
            threads_meta = self._load_threads()
            if space_id in threads_meta:
                threads_meta.pop(space_id, None)
                self._save_threads(threads_meta)

    def _ensure_started(self) -> None:
        write_sites_index(self.config, self._data_dir / "sites.txt")
        mcp_url = self._tools.start()
        if not self._started:
            self.runtime.start(mcp_url=mcp_url, workdir=self._data_dir)
            self._started = True

    def handle_message(
        self,
        *,
        space_id: str,
        user_id: str,
        channel: str,
        text: str,
        on_approval: ApprovalHandler | None = None,
        on_login: LoginHandler | None = None,
        on_update: UpdateHandler | None = None,
        on_report: Callable[[dict[str, Any]], None] | None = None,
    ) -> TurnReply:
        """Process one user message in that space's persistent thread."""
        session_id = f"{channel}:{space_id}"
        with using_trace_attributes(user_id=user_id, session_id=session_id):
            return self._run_turn(
                space_id=space_id,
                user_id=user_id,
                channel=channel,
                session_id=session_id,
                text=text,
                on_approval=on_approval,
                on_login=on_login,
                on_update=on_update,
                on_report=on_report,
            )

    @observe_span(name="chat.turn", span_type="agent", tags=["cancelguard", "codex-sdk"])
    def _run_turn(
        self,
        *,
        space_id: str,
        user_id: str,
        channel: str,
        session_id: str,
        text: str,
        on_approval: ApprovalHandler | None,
        on_login: LoginHandler | None,
        on_update: UpdateHandler | None,
        on_report: Callable[[dict[str, Any]], None] | None = None,
    ) -> TurnReply:
        t0 = time.perf_counter()
        turn_id = f"turn_{uuid.uuid4().hex[:10]}"
        trace_id = get_current_trace_id()
        trace_url = build_trace_url(trace_id)
        session_url = build_session_url(session_id)

        with self._lock:
            self._ensure_started()
            threads_meta = self._load_threads()
            meta = dict(threads_meta.get(space_id) or {})
            saved_tid = meta.get("thread_id") or ""

            # Seed links with prior browser/cancel run so asking "trace url" returns that run's trace
            links = {
                "site_id": meta.get("site_id") or "",
                "notte_url": meta.get("notte_url") or "",
                "trace_url": meta.get("trace_url") or trace_url or "",
                "session_url": meta.get("session_url") or session_url or "",
            }

            update_trace(
                user_id=user_id,
                session_id=session_id,
                tags=["cancelguard", "codex-sdk", channel],
                metadata={"space_id": space_id, "thread_id": saved_tid or "new"},
            )
            update_span(
                name="chat.turn",
                input={"space_id": space_id, "channel": channel, "resumed": bool(saved_tid), "text": text[:500]},
            )

            ctx = TurnContext(
                space_id=space_id,
                channel=channel,
                approval_handler=on_approval,
                login_handler=on_login,
                update_handler=on_update,
                report_handler=on_report,
                request_text=text,
                parent_trace_context=capture_trace_context(),
                links=links,
            )

            inbox = self.config.primitive.email_address or "agent@tiny-frog.primitive.email"
            instructions = self._instructions_override or build_developer_instructions(inbox_addr=inbox, sites_file="sites.txt", channel=channel)

            with self._tools.turn_context(ctx):
                result = self.runtime.run_turn(thread_id=saved_tid, instructions=instructions, text=text)

            elapsed_sec = round(time.perf_counter() - t0, 2)
            did_browser = bool(ctx.browser_info is not None or ctx.final_report is not None)

            meta["thread_id"] = result.thread_id
            if did_browser or not meta.get("trace_url"):
                if ctx.links.get("site_id"):
                    meta["site_id"] = ctx.links["site_id"]
                if ctx.links.get("notte_url"):
                    meta["notte_url"] = ctx.links["notte_url"]
                if trace_url:
                    meta["trace_url"] = trace_url
                if session_url:
                    meta["session_url"] = session_url
            threads_meta[space_id] = meta
            self._save_threads(threads_meta)

            new_lessons: list[str] = []
            if did_browser:
                report = ctx.final_report or {
                    "site_id": ctx.site_id,
                    "outcome": "blocked",
                    "confirmation_code": "",
                    "summary": result.final_response or "",
                }
                run_record: dict[str, Any] = {
                    "run_id": turn_id,
                    "site_id": report.get("site_id") or ctx.site_id,
                    "outcome": report.get("outcome") or "blocked",
                    "confirmation_code": report.get("confirmation_code") or "",
                    "summary": report.get("summary") or (result.final_response or ""),
                    "steps": len(ctx.trajectory),
                    "elapsed_sec": elapsed_sec,
                    "notte_url": meta.get("notte_url") or "",
                    "trace_id": trace_id,
                    "trace_url": trace_url,
                    "session_url": session_url,
                    "trajectory": ctx.trajectory,
                }
                if self.learn and ctx.trajectory and run_record["site_id"] not in ("", "chat", "custom"):
                    new_lessons = learn_from_run(
                        site_id=run_record["site_id"],
                        run_result=run_record,
                        llm_config=self.config.llm,
                        tracing_config=self.config.tracing,
                        state_store=self.state_store,
                        complete=self._complete,
                    )
                    run_record["new_lessons"] = new_lessons
                self.state_store.record_run(run_record)

            reply_text = (result.final_response or "").strip()
            if not reply_text and ctx.final_report:
                rep = ctx.final_report
                code = f" (confirmation: {rep['confirmation_code']})" if rep.get("confirmation_code") else ""
                reply_text = f"{rep.get('site_id')}: {rep.get('outcome')}{code}. {rep.get('summary') or ''}".strip()
            reply_text = reply_text or "Done."

            update_span(
                name=f"cancel.{ctx.site_id}" if did_browser and ctx.site_id != "chat" else "chat.turn",
                output={
                    "thread_id": result.thread_id,
                    "did_browser_task": did_browser,
                    "site_id": ctx.site_id,
                    "steps": len(ctx.trajectory),
                    "elapsed_sec": elapsed_sec,
                    "reply": reply_text[:400],
                    "new_lessons_count": len(new_lessons),
                },
            )
            return TurnReply(
                reply=reply_text,
                thread_id=result.thread_id,
                session_id=session_id,
                site_id=ctx.site_id,
                did_browser_task=did_browser,
                steps=len(ctx.trajectory),
                elapsed_sec=elapsed_sec,
                notte_url=meta.get("notte_url") or "",
                trace_url=meta.get("trace_url") or trace_url,
                session_url=meta.get("session_url") or session_url,
                new_lessons=tuple(new_lessons),
                trajectory=tuple(ctx.trajectory),
            )

    def close(self) -> None:
        if self._owns_runtime:
            self.runtime.close()
        if self._owns_tools:
            self._tools.close()

    def __enter__(self) -> Agent:
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()
