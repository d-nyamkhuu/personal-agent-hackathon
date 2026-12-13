"""TraceRoot backend for `agent.tracing` (the `traceroot` SDK; spans are OpenTelemetry underneath)."""

from __future__ import annotations

from typing import Any, Callable, ContextManager
from urllib.parse import quote

from .config import DEFAULT_TRACEROOT_HOST_URL, TracingConfig


class TraceRootBackend:
    def __init__(self, config: TracingConfig, *, redact: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
        import os

        import traceroot

        self._tr = traceroot
        self.api_key = config.api_key
        self.host_url = (config.host_url or DEFAULT_TRACEROOT_HOST_URL).rstrip("/")
        self.project_id = config.project_id
        # Keep the SDK's own env lookups consistent without overwriting explicit user values.
        os.environ.setdefault("TRACEROOT_API_KEY", self.api_key)
        traceroot.initialize(
            api_key=self.api_key,
            host_url=self.host_url,
            enabled=True,
            integrations=[],  # explicit spans only; no auto-instrumentation
            redact=redact,
        )

    def observe(self, func: Any, *, name: str, span_type: str, tags: list[str] | None) -> Any:
        return self._tr.observe(name=name, type=span_type, tags=tags, capture_input=False, capture_output=False)(func)

    def update_span(self, **attrs: Any) -> None:
        self._tr.update_current_span(**attrs)

    def update_trace(self, **attrs: Any) -> None:
        self._tr.update_current_trace(**attrs)

    def using_attributes(self, *, user_id: str | None, session_id: str | None) -> ContextManager[Any]:
        kwargs = {k: v for k, v in (("user_id", user_id), ("session_id", session_id)) if v}
        return self._tr.using_attributes(**kwargs)

    def current_trace_id(self) -> str | None:
        tid = self._tr.get_current_trace_id()
        return str(tid) if tid else None

    def _ui(self, kind: str, param: str, value: str) -> str:
        project = f"/projects/{self.project_id}" if self.project_id else ""
        return f"{self.host_url}{project}/{kind}?{param}={quote(value, safe='')}"

    def trace_url(self, trace_id: str) -> str | None:
        return self._ui("traces", "traceId", trace_id)

    def session_url(self, session_id: str) -> str | None:
        return self._ui("sessions", "sessionId", session_id)

    def fetch_trace(self, trace_id: str) -> dict[str, Any] | None:
        import httpx

        resp = httpx.get(
            f"{self.host_url}/api/v1/public/traces/{trace_id}",
            params={"fields": "full"},
            headers={"Authorization": f"Bearer {self.api_key}"},
            timeout=15.0,
        )
        if resp.status_code != 200:
            return None
        data = resp.json()
        return data if isinstance(data, dict) else None

    def flush(self) -> None:
        self._tr.flush()
