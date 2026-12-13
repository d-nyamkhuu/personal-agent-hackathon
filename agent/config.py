"""Minimal configuration loader for CancelGuard (reads `.env` and `.env.local`)."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parent.parent

DEFAULT_PHOTON_ORIGIN = "https://api.photon.codes"
DEFAULT_PHOTON_VERSION = "2026-07-01"
DEFAULT_PHOTON_PLATFORMS = ("imessage",)
DEFAULT_PHOTON_CURSOR_FILE = REPO_ROOT / ".photon" / "cursor.json"

DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
DEFAULT_NOTTE_API_URL = "https://api.notte.cc"
DEFAULT_PRIMITIVE_API_URL = "https://api.primitive.dev/v1"
DEFAULT_TRACEROOT_HOST_URL = "https://app.traceroot.ai"


def _csv_tuple(raw: str | None, default: tuple[str, ...] = ()) -> tuple[str, ...]:
    if not raw or not raw.strip():
        return default
    parts = [p.strip().lower() for p in raw.split(",") if p.strip()]
    return tuple(parts) if parts else default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class PhotonConfig:
    project_id: str = ""
    api_key: str = ""
    agent_handle: str = ""
    allowed_senders: tuple[str, ...] = ()
    allowed_platforms: tuple[str, ...] = DEFAULT_PHOTON_PLATFORMS
    allow_any_sender: bool = False
    api_origin: str = DEFAULT_PHOTON_ORIGIN
    api_version: str = DEFAULT_PHOTON_VERSION
    cursor_file: Path = DEFAULT_PHOTON_CURSOR_FILE

    @property
    def is_configured(self) -> bool:
        return bool(self.project_id and self.api_key and self.agent_handle)


@dataclass(frozen=True)
class BrowserConfig:
    backend: str = "auto"  # "notte", "local", or "auto" (Notte when NOTTE_API_KEY is set)


@dataclass(frozen=True)
class NotteConfig:
    api_key: str = ""
    api_url: str = DEFAULT_NOTTE_API_URL
    browser_type: str = "chromium"
    vault_id: str = ""
    proxies: bool = False
    solve_captchas: bool = False
    idle_timeout_minutes: int = 5
    max_duration_minutes: int = 15

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key)


@dataclass(frozen=True)
class PrimitiveConfig:
    api_key: str = ""
    api_url: str = DEFAULT_PRIMITIVE_API_URL
    mcp_url: str = ""
    email_address: str = ""
    mode: str = "auto"

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key or self.mcp_url)


@dataclass(frozen=True)
class TracingConfig:
    """Tracing backend settings. `provider` picks the backend in `agent.tracing` ("traceroot" today)."""

    provider: str = "traceroot"
    api_key: str = ""
    host_url: str = DEFAULT_TRACEROOT_HOST_URL
    project_id: str = ""
    enabled: bool = True

    @property
    def is_configured(self) -> bool:
        return self.enabled and bool(self.api_key)


@dataclass(frozen=True)
class LLMConfig:
    api_key: str = ""
    base_url: str = DEFAULT_OPENAI_BASE_URL
    model: str = "gpt-6-luna"
    codex_binary: str | None = None
    codex_model: str | None = None
    vision: bool = True

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key)


@dataclass(frozen=True)
class AgentConfig:
    photon: PhotonConfig
    notte: NotteConfig
    primitive: PrimitiveConfig
    tracing: TracingConfig
    llm: LLMConfig
    browser: BrowserConfig = field(default_factory=BrowserConfig)
    bench_url: str = ""
    vault_file: Path | None = None
    approval_timeout_sec: int = 300
    in_smolvm: bool = False
    # "imessage" (default, production) or "pab" (personal-agent-bench via the Harbor adapter).
    mode: str = "imessage"
    # Extra streamable-HTTP MCP servers handed straight to Codex (e.g. the bench's baymail / baycal).
    extra_mcp_servers: dict[str, str] = field(default_factory=dict)
    # Money clicks at or below this amount skip the approval gate (Kai's R1 asks above $300).
    gate_min_amount_usd: float = 0.0


def _read_traceroot_local_config() -> dict[str, Any]:
    cfg_path = REPO_ROOT / ".traceroot" / "config.json"
    if not cfg_path.is_file():
        return {}
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def load_config(*, env_files: tuple[Path, ...] | None = None, override_env: bool = False) -> AgentConfig:
    """Load configuration from `.env`, `.env.local`, and process environment."""
    for f in env_files or (REPO_ROOT / ".env", REPO_ROOT / ".env.local"):
        if f.is_file():
            load_dotenv(f, override=override_env)

    senders: list[str] = []
    for var in ("PHOTON_ALLOWED_SENDERS", "PHOTON_TEST_SENDER"):
        for item in os.environ.get(var, "").split(","):
            cleaned = item.strip()
            if cleaned and cleaned not in senders:
                senders.append(cleaned)

    photon = PhotonConfig(
        project_id=os.environ.get("PHOTON_PROJECT_ID", "").strip(),
        api_key=os.environ.get("PHOTON_API_KEY", "").strip(),
        agent_handle=os.environ.get("PHOTON_AGENT_HANDLE", "").strip(),
        allowed_senders=tuple(senders),
        allowed_platforms=_csv_tuple(os.environ.get("PHOTON_ALLOWED_PLATFORMS"), DEFAULT_PHOTON_PLATFORMS),
        allow_any_sender=_env_bool("PHOTON_ALLOW_ANY_SENDER", False),
        api_origin=os.environ.get("PHOTON_API_ORIGIN", DEFAULT_PHOTON_ORIGIN).strip() or DEFAULT_PHOTON_ORIGIN,
        cursor_file=Path(
            os.environ.get("PHOTON_CURSOR_FILE", str(DEFAULT_PHOTON_CURSOR_FILE)).strip()
            or str(DEFAULT_PHOTON_CURSOR_FILE)
        ),
    )

    notte = NotteConfig(
        api_key=os.environ.get("NOTTE_API_KEY", "").strip(),
        api_url=os.environ.get("NOTTE_API_URL", DEFAULT_NOTTE_API_URL).strip().rstrip("/") or DEFAULT_NOTTE_API_URL,
        browser_type=os.environ.get("NOTTE_BROWSER_TYPE", "chromium").strip() or "chromium",
        vault_id=os.environ.get("NOTTE_VAULT_ID", "").strip(),
        proxies=_env_bool("NOTTE_PROXIES", False),
        solve_captchas=_env_bool("NOTTE_SOLVE_CAPTCHAS", False),
    )

    bench_url = os.environ.get("DARKCANCEL_BENCH_URL", "").strip().rstrip("/")
    prim_key = os.environ.get("PRIMITIVE_API_KEY", "").strip()
    prim_mcp = os.environ.get("PRIMITIVE_MCP_URL", "").strip()
    if not prim_mcp and bench_url and not prim_key:
        prim_mcp = f"{bench_url}/primitive/mcp"

    prim_email = os.environ.get("PRIMITIVE_EMAIL_ADDRESS", "").strip()
    if not prim_email and bench_url and not prim_key:
        prim_email = "kai.agent@darkcancel.primitive.email"

    primitive = PrimitiveConfig(
        api_key=prim_key,
        api_url=os.environ.get("PRIMITIVE_API_URL", DEFAULT_PRIMITIVE_API_URL).strip().rstrip("/") or DEFAULT_PRIMITIVE_API_URL,
        mcp_url=prim_mcp,
        email_address=prim_email,
        mode=os.environ.get("PRIMITIVE_MODE", "auto").strip().lower() or "auto",
    )

    tr_local = _read_traceroot_local_config()
    tracing = TracingConfig(
        provider=os.environ.get("TRACING_PROVIDER", "traceroot").strip().lower() or "traceroot",
        api_key=os.environ.get("TRACEROOT_API_KEY", "").strip(),
        host_url=(os.environ.get("TRACEROOT_HOST_URL", "").strip() or str(tr_local.get("host_url") or DEFAULT_TRACEROOT_HOST_URL)).rstrip("/"),
        project_id=os.environ.get("TRACEROOT_PROJECT_ID", "").strip() or str(tr_local.get("project_id") or ""),
        enabled=_env_bool("TRACEROOT_ENABLED", True),
    )

    llm = LLMConfig(
        api_key=os.environ.get("OPENAI_API_KEY", "").strip(),
        base_url=os.environ.get("OPENAI_BASE_URL", DEFAULT_OPENAI_BASE_URL).strip().rstrip("/") or DEFAULT_OPENAI_BASE_URL,
        model=os.environ.get("AGENT_MODEL", "gpt-6-luna").strip() or "gpt-6-luna",
        codex_binary=os.environ.get("CODEX_BIN", "").strip() or None,
        codex_model=os.environ.get("CODEX_MODEL", "").strip() or None,
        vision=_env_bool("AGENT_VISION", True),
    )

    vault_raw = os.environ.get("AGENT_VAULT_FILE", "").strip()
    extra_mcp: dict[str, str] = {}
    raw_mcp = os.environ.get("CANCELGUARD_EXTRA_MCP", "").strip()
    if raw_mcp:
        try:
            parsed = json.loads(raw_mcp)
            if isinstance(parsed, dict):
                extra_mcp = {str(k): str(v) for k, v in parsed.items() if v}
        except json.JSONDecodeError:
            pass
    return AgentConfig(
        photon=photon,
        notte=notte,
        primitive=primitive,
        tracing=tracing,
        browser=BrowserConfig(backend=os.environ.get("BROWSER_BACKEND", "auto").strip().lower() or "auto"),
        llm=llm,
        bench_url=bench_url,
        vault_file=Path(vault_raw) if vault_raw else None,
        approval_timeout_sec=int(os.environ.get("APPROVAL_TIMEOUT_SEC", "300") or "300"),
        in_smolvm=_env_bool("IN_SMOLVM", False),
        mode=os.environ.get("CANCELGUARD_MODE", "imessage").strip().lower() or "imessage",
        extra_mcp_servers=extra_mcp,
        gate_min_amount_usd=float(os.environ.get("GATE_MIN_AMOUNT_USD", "0") or "0"),
    )
