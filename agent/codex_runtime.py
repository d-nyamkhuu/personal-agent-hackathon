"""`AgentRuntime` backed by the official `openai-codex` SDK (Codex app-server, persistent threads)."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from openai_codex import ApprovalMode, Codex, CodexConfig, Sandbox

from .config import AgentConfig
from .runtime import RuntimeResult
from .tracing import observe_span, update_span

logger = logging.getLogger("agent.codex")

SECRETS_HIDDEN_FROM_CODEX = (
    "NOTTE_API_KEY",
    "PHOTON_API_KEY",
    "PRIMITIVE_API_KEY",
    "TRACEROOT_API_KEY",
    "SMOL_API_KEY",
)


def _usage(result: Any) -> dict[str, int]:
    last = getattr(getattr(result, "usage", None), "last", None)
    if not last:
        return {}
    return {"input_tokens": int(last.input_tokens or 0), "output_tokens": int(last.output_tokens or 0)}


class CodexRuntime:
    """Codex in a locked-down app-server: read-only sandbox, built-in tools off, secrets out of its env."""

    def __init__(self, config: AgentConfig, *, client: Codex | None = None) -> None:
        self.config = config
        self._codex: Codex | None = client
        self._owns_codex = client is None
        self._workdir = Path(".")
        self._codex_home = Path("codex_home")

    @property
    def model(self) -> str | None:
        return self.config.llm.codex_model

    def start(self, *, mcp_url: str, workdir: Path) -> None:
        self._workdir = workdir
        self._codex_home = workdir / "codex_home"
        if self._codex is not None:
            return
        self._codex_home.mkdir(parents=True, exist_ok=True)
        # Codex never needs to write files, reach the network, or see secrets: the browser, email and
        # chat all run in our MCP server. Read-only sandbox + no network for shell commands + a
        # shell env that drops every *KEY*/*SECRET*/*TOKEN* variable.
        config_lines = [
            'approval_policy = "never"',
            'sandbox_mode = "read-only"',
            'web_search = "disabled"',
            "",
            "[sandbox_workspace_write]",
            "network_access = false",
            "",
            # Remove every built-in tool that could reach files, the network, or a browser outside
            # the gated MCP tools: no shell / exec, no Codex browser, no web search, no plugins/apps.
            "[features]",
            "shell_tool = false",
            "unified_exec = false",
            "browser_use = false",
            "browser_use_external = false",
            "apps = false",
            "plugins = false",
            "image_generation = false",
            "multi_agent = false",
            "view_image = false",
            "",
            "[shell_environment_policy]",
            'inherit = "core"',
            "ignore_default_excludes = false",
            'exclude = ["*KEY*", "*SECRET*", "*TOKEN*", "*PASSWORD*", "PHOTON_*", "NOTTE_*", "PRIMITIVE_*", "TRACEROOT_*"]',
            "",
            "[mcp_servers.cancelguard]",
            f"url = {json.dumps(mcp_url)}",
            # Our own localhost tools server enforces the trust gates itself, so Codex may call it
            # without a prompt (approval_policy=never would otherwise deny every call in read-only mode).
            'default_tools_approval_mode = "approve"',
            "tool_timeout_sec = 360",
            "startup_timeout_sec = 30",
        ]
        for name, url in sorted(self.config.extra_mcp_servers.items()):
            safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in name)
            config_lines += [
                "",
                f"[mcp_servers.{safe}]",
                f"url = {json.dumps(url)}",
                'default_tools_approval_mode = "approve"',
                "tool_timeout_sec = 120",
                "startup_timeout_sec = 30",
            ]
        (self._codex_home / "config.toml").write_text("\n".join(config_lines) + "\n", encoding="utf-8")

        env = {"CODEX_HOME": str(self._codex_home)}
        # The Codex process only needs its own OpenAI credentials; blank the other services' secrets.
        for var in SECRETS_HIDDEN_FROM_CODEX:
            if os.environ.get(var):
                env[var] = ""
        if self.config.llm.base_url and self.config.llm.base_url != "https://api.openai.com/v1":
            env["OPENAI_BASE_URL"] = self.config.llm.base_url

        codex = Codex(
            CodexConfig(
                codex_bin=self.config.llm.codex_binary,
                cwd=str(self._workdir),
                env=env,
            )
        )
        if self.config.llm.api_key:
            codex.login_api_key(self.config.llm.api_key)
        self._codex = codex

    def run_turn(self, *, thread_id: str, instructions: str, text: str) -> RuntimeResult:
        if self._codex is None:
            raise RuntimeError("CodexRuntime.start() must be called before run_turn()")
        thread = self._get_or_create_thread(self._codex, thread_id, instructions=instructions, model=self.model)
        result = self._run_codex_turn_span(thread, text, model=self.model)
        return RuntimeResult(thread_id=thread.id, final_response=result.final_response or "", usage=_usage(result))

    def _get_or_create_thread(self, codex: Codex, saved_tid: str, *, instructions: str, model: str | None) -> Any:
        if saved_tid:
            try:
                return codex.thread_resume(
                    saved_tid,
                    approval_mode=ApprovalMode.deny_all,
                    cwd=str(self._workdir),
                    sandbox=Sandbox.read_only,
                    model=model,
                )
            except Exception as exc:
                logger.warning("Failed to resume Codex thread %s (%s); starting fresh thread", saved_tid, exc)
        return codex.thread_start(
            approval_mode=ApprovalMode.deny_all,
            cwd=str(self._workdir),
            sandbox=Sandbox.read_only,
            developer_instructions=instructions,
            model=model,
        )

    @observe_span(name="codex.turn", span_type="llm")
    def _run_codex_turn_span(self, thread: Any, text: str, *, model: str | None) -> Any:
        update_span(model=model or "codex-default", input={"thread_id": thread.id, "text": text[:500]})
        result = thread.run(text)
        update_span(
            model=model or "codex-default",
            usage=_usage(result) or None,
            output={
                "status": str(getattr(result, "status", "")),
                "duration_ms": getattr(result, "duration_ms", None),
                "final_response": (getattr(result, "final_response", None) or "")[:500],
            },
        )
        return result

    def close(self) -> None:
        if self._owns_codex and self._codex is not None:
            try:
                self._codex.close()
            except Exception:
                pass
            self._codex = None
