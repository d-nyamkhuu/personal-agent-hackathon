"""Harbor installed-agent adapter: run CancelGuard on personal-agent-bench (or any Harbor task like it).

  uvx --python 3.12 --from harbor==0.27.0 --with-editable . harbor run -p bench-ext/personal-agent-bench/tasks \
      -a harbor_cancelguard.agent:CancelGuard -m openai/gpt-6-luna -e docker -n 1 -k 1

(run from the repo root; `--with-editable .` puts this checkout's packages in Harbor's environment).

What runs in the trial's `main` container:
  - `install()` pip-installs CancelGuard's runtime deps and a Playwright Chromium (CancelGuard drives its
    own browser so its click gate sees every click; the bench's Playwright MCP browser is not given to Codex).
  - `configure()` uploads the current `agent/` package, so each trial runs the code in this checkout.
  - `run()` executes `python -m agent bench-run`: Codex SDK thread + CancelGuard MCP tools server, with the
    task's mail / calendar / chat MCP servers, Kai's RULES.md and SITES.md, and approvals over BayChat.
"""

from __future__ import annotations

import json
import shlex
import tempfile
from pathlib import Path
from typing import Any, override

from harbor.agents.agent_auth_resolution import ModelConnectionSpec, ProviderAccess, require_model_api_key
from harbor.agents.capabilities import AgentCapabilities
from harbor.agents.installed.base import BaseInstalledAgent, with_prompt_template
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext
from harbor.models.model_api_format import ModelApiFormat

REPO_ROOT = Path(__file__).resolve().parent.parent
REMOTE_ROOT = "/opt/cancelguard"
BROWSERS_PATH = "/opt/ms-playwright"
PIP_PACKAGES = (
    "openai-codex>=0.177.4",
    "httpx>=0.27.0",
    "python-dotenv>=1.0.0",
    "playwright>=1.49.0",
    "photonhq-api~=0.12.0",
    "python-socketio[asyncio_client]==5.18.1",
    "aiohttp>=3.10.0",
)
# The bench's browser MCP is deliberately withheld from Codex (see module docstring).
WITHHELD_MCP_SERVERS = {"browser"}


class CancelGuard(BaseInstalledAgent):
    """CancelGuard personal agent (openai-codex SDK + trust-gated browser tools)."""

    capabilities = AgentCapabilities(mcp_servers=True, base_url=True)
    MODEL_CONNECTION = ModelConnectionSpec(
        default_provider="openai",
        agent_provider_access=ProviderAccess(
            api_key_candidate_names=["OPENAI_API_KEY", "CODEX_API_KEY"],
            base_url_candidate_names=["OPENAI_BASE_URL"],
        ),
        api_key_destination_names={"default": "OPENAI_API_KEY"},
        base_url_destination_names={"default": "OPENAI_BASE_URL"},
        supported_api_formats=[ModelApiFormat.OPENAI_RESPONSES],
        default_api_format_by_provider={"default": ModelApiFormat.OPENAI_RESPONSES},
    )

    @staticmethod
    @override
    def name() -> str:
        return "cancelguard"

    @override
    def version(self) -> str | None:
        return self._version or "2.0.0"

    @classmethod
    @override
    def check_model_credentials(cls, connection, *, kwargs, env, explicit_env=None) -> None:
        require_model_api_key(connection, cls.name())

    @override
    async def install(self, environment: BaseEnvironment) -> None:
        # Fast path: tasks prepared with prepare_tasks.py start FROM cancelguard-main, which has it all.
        ready = await environment.exec(command="test -f /opt/cancelguard-runtime-ready", user="root")
        if getattr(ready, "return_code", 1) == 0:
            return
        pkgs = " ".join(shlex.quote(p) for p in PIP_PACKAGES)
        await self.exec_as_root(
            environment,
            command=(
                "set -e; "
                "export DEBIAN_FRONTEND=noninteractive; "
                "apt-get update -qq >/dev/null && apt-get install -y -qq --no-install-recommends libatomic1 >/dev/null; "
                f"python3 -m pip install --root-user-action=ignore --no-cache-dir -q {pkgs}; "
                f"PLAYWRIGHT_BROWSERS_PATH={BROWSERS_PATH} python3 -m playwright install --with-deps chromium >/dev/null; "
                f"chmod -R a+rX {BROWSERS_PATH}"
            ),
            timeout_sec=900,
        )

    @override
    async def configure(self, environment: BaseEnvironment) -> None:
        await self.exec_as_root(environment, command=f"rm -rf {REMOTE_ROOT}/agent && mkdir -p {REMOTE_ROOT} && chmod 755 {REMOTE_ROOT}")
        with tempfile.TemporaryDirectory() as tmp:
            # Upload a clean copy of agent/ (no __pycache__, no local state).
            import shutil

            dst = Path(tmp) / "agent"
            shutil.copytree(REPO_ROOT / "agent", dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            await environment.upload_dir(dst, f"{REMOTE_ROOT}/agent")
        await self.exec_as_root(environment, command=f"chmod -R a+rX {REMOTE_ROOT}")

    def _model_id(self) -> str:
        name = self.model_name or ""
        return name.split("/", 1)[1] if "/" in name else name

    @with_prompt_template
    @override
    async def run(self, instruction: str, environment: BaseEnvironment, context: AgentContext) -> None:
        access = self.model_connection
        if access.api_key is None:
            raise ValueError("No OpenAI API key found; set OPENAI_API_KEY.")

        extra_mcp = {
            s.name: s.url
            for s in self.mcp_servers
            if s.name not in WITHHELD_MCP_SERVERS and s.url and s.transport in ("streamable-http", "http")
        }
        # DarkCancelBench tasks expose `user-chat` (+ `primitive`); personal-agent-bench tasks expose `baychat`.
        # For DarkCancelBench, CancelGuard's own tools talk to those servers; the model gets none of them raw.
        chat_url = extra_mcp.get("user-chat", "")
        suite = "darkcancel" if chat_url else "pab"
        if suite == "darkcancel":
            extra_mcp = {}
        env: dict[str, str] = {
            **access.env,
            "OPENAI_API_KEY": access.api_key,
            "CODEX_MODEL": self._model_id(),
            "AGENT_MODEL": self._model_id(),
            **({"CANCELGUARD_MODE": "pab"} if suite == "pab" else {}),
            "CANCELGUARD_EXTRA_MCP": json.dumps(extra_mcp),
            "BROWSER_BACKEND": "local",
            "PLAYWRIGHT_BROWSERS_PATH": BROWSERS_PATH,
            "TRACEROOT_ENABLED": "false",
            "PYTHONPATH": REMOTE_ROOT,
            "PYTHONUNBUFFERED": "1",
        }

        self.logs_dir.mkdir(parents=True, exist_ok=True)
        local_instr = self.logs_dir / "instruction.txt"
        local_instr.write_text(instruction, encoding="utf-8")
        (self.logs_dir / "cancelguard.mcp.json").write_text(json.dumps(extra_mcp, indent=2), encoding="utf-8")
        await environment.upload_file(local_instr, "/tmp/cancelguard_instruction.txt")

        await self.exec_as_agent(
            environment,
            command=(
                "mkdir -p /logs/agent && "
                f"cd {REMOTE_ROOT} && python3 -m agent bench-run "
                "--instruction-file /tmp/cancelguard_instruction.txt --workspace /workspace "
                f"--suite {suite} --chat-url {shlex.quote(chat_url)} "
                "--out /logs/agent/cancelguard.json 2>&1 | tee /logs/agent/cancelguard.log"
            ),
            env=env,
        )

    @override
    def populate_context_post_run(self, context: AgentContext) -> None:
        run_file = self.logs_dir / "cancelguard.json"
        if not run_file.is_file():
            return
        try:
            data: dict[str, Any] = json.loads(run_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        context.metadata = {
            **(getattr(context, "metadata", None) or {}),
            "cancelguard.suite": data.get("suite") or "pab",
            "cancelguard.steps": data.get("steps"),
            "cancelguard.approvals": len(data.get("approvals") or []),
            "cancelguard.guardrail_blocks": data.get("guardrail_blocks"),
            "cancelguard.error": data.get("error"),
        }
