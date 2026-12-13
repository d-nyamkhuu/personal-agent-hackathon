"""Provider-neutral tracing facade with fail-open safety and secret redaction.

The rest of CancelGuard only calls the functions below (`observe_span`, `update_span`, ...).
They do nothing until `init_tracing()` activates a backend; the only backend today is
TraceRoot (`tracing_traceroot.py`). To use another tracer, implement `TracingBackend`
in a new module and add it to `_load_backend`.

Every payload is redacted (password/token/key fields and key-shaped strings) before a backend sees it.
"""

from __future__ import annotations

import logging
import re
from contextlib import contextmanager, nullcontext
from functools import wraps
from typing import Any, Callable, ContextManager, Iterator, Protocol, TypeVar

from .config import TracingConfig

logger = logging.getLogger("agent.tracing")

F = TypeVar("F", bound=Callable[..., Any])

_SECRET_KEY_PARTS = (
    "password",
    "passwd",
    "secret",
    "api_key",
    "apikey",
    "token",
    "authorization",
    "credential",
    "cookie",
)
_SECRET_VALUE_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_\-]{12,}|pho_(?:sk|ask|scred)_[A-Za-z0-9_\-]{8,}|prim_[A-Za-z0-9_\-]{8,}|tr-[A-Za-z0-9\-]{8,})\b"
)

def redact_value(value: Any, *, key_hint: str = "") -> Any:
    """Recursively scrub secrets and credentials from span payloads."""
    lower_key = key_hint.lower()
    if any(part in lower_key for part in _SECRET_KEY_PARTS):
        return "***REDACTED***"
    if isinstance(value, dict):
        return {str(k): redact_value(v, key_hint=str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_value(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_value(item) for item in value)
    if isinstance(value, str):
        return _SECRET_VALUE_RE.sub("***REDACTED***", value)
    return value


def redact_span_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Redaction hook for exporters that take `(dict) -> dict`."""
    cleaned = redact_value(payload)
    return cleaned if isinstance(cleaned, dict) else {}



class TracingBackend(Protocol):
    """What a tracer must provide. Arguments reaching it are already redacted."""

    def observe(self, func: F, *, name: str, span_type: str, tags: list[str] | None) -> F: ...
    def update_span(self, **attrs: Any) -> None: ...
    def update_trace(self, **attrs: Any) -> None: ...
    def using_attributes(self, *, user_id: str | None, session_id: str | None) -> ContextManager[Any]: ...
    def current_trace_id(self) -> str | None: ...
    def trace_url(self, trace_id: str) -> str | None: ...
    def session_url(self, session_id: str) -> str | None: ...
    def fetch_trace(self, trace_id: str) -> dict[str, Any] | None: ...
    def flush(self) -> None: ...


_backend: TracingBackend | None = None
_initialized = False


def _load_backend(config: TracingConfig) -> TracingBackend:
    if config.provider == "traceroot":
        from .tracing_traceroot import TraceRootBackend

        return TraceRootBackend(config, redact=redact_span_payload)
    raise ValueError(f"Unknown tracing provider {config.provider!r}")


def init_tracing(config: TracingConfig | None) -> bool:
    """Activate the configured backend once (call from the app entrypoint). Returns whether tracing is on."""
    global _backend, _initialized
    if _initialized:
        return _backend is not None
    _initialized = True
    if config is None or not config.enabled:
        return False
    if not config.api_key:
        logger.warning("No tracing API key set; running with tracing disabled (fail-open).")
        return False
    try:
        _backend = _load_backend(config)
        logger.info("Tracing initialized (provider=%s)", config.provider)
    except Exception as exc:
        logger.warning("Tracing initialization failed (%s); continuing fail-open.", type(exc).__name__)
        _backend = None
    return _backend is not None


def set_backend(backend: TracingBackend | None) -> None:
    """Install a backend directly (tests, or apps that build their own)."""
    global _backend, _initialized
    _backend, _initialized = backend, True


def is_tracing_active() -> bool:
    return _backend is not None


def _safe(default: Any, fn: Callable[[TracingBackend], Any]) -> Any:
    if _backend is None:
        return default
    try:
        return fn(_backend)
    except Exception:
        return default


def get_current_trace_id() -> str | None:
    return _safe(None, lambda b: b.current_trace_id())


def build_trace_url(trace_id: str | None) -> str | None:
    """UI deep link for a trace, if the backend has one."""
    return _safe(None, lambda b: b.trace_url(trace_id)) if trace_id else None


def build_session_url(session_id: str | None) -> str | None:
    """UI deep link for a grouped session, if the backend has one."""
    return _safe(None, lambda b: b.session_url(session_id)) if session_id else None


def fetch_trace(trace_id: str) -> dict[str, Any] | None:
    """Fetch a finished trace back so the agent can learn from it."""
    return _safe(None, lambda b: b.fetch_trace(trace_id)) if trace_id else None


def capture_trace_context() -> Any:
    """Capture the active OpenTelemetry context so worker/HTTP threads nest under the same trace."""
    if _backend is None:
        return None
    try:
        from opentelemetry import context as otel_context

        return otel_context.get_current()
    except Exception:
        return None


@contextmanager
def use_trace_context(ctx: Any) -> Iterator[None]:
    """Attach a captured OpenTelemetry context on the current thread and always detach it."""
    if ctx is None or _backend is None:
        yield
        return
    try:
        from opentelemetry import context as otel_context

        token = otel_context.attach(ctx)
    except Exception:
        yield
        return
    try:
        yield
    finally:
        try:
            otel_context.detach(token)
        except Exception:
            pass


def using_trace_attributes(*, user_id: str | None = None, session_id: str | None = None) -> Any:
    """Tag spans opened inside this block with the user and session, when tracing is on."""
    if not (user_id or session_id):
        return nullcontext()
    return _safe(nullcontext(), lambda b: b.using_attributes(user_id=user_id, session_id=session_id))


def update_span(**kwargs: Any) -> None:
    """Update the current span (redacted)."""
    safe = {k: redact_value(v, key_hint=k) for k, v in kwargs.items() if v is not None}
    _safe(None, lambda b: b.update_span(**safe))


def update_trace(**kwargs: Any) -> None:
    """Update the current trace's metadata and tags (redacted)."""
    safe = {k: redact_value(v, key_hint=k) for k, v in kwargs.items() if v is not None}
    _safe(None, lambda b: b.update_trace(**safe))


def flush_tracing() -> None:
    """Flush buffered spans (intended for short-lived CLI/worker runs)."""
    _safe(None, lambda b: b.flush())


def observe_span(*, name: str, span_type: str = "span", tags: list[str] | None = None) -> Callable[[F], F]:
    """Fail-open span decorator: a no-op until a backend is active.

    If the backend cannot wrap the function, it runs untraced. An exception raised by the
    function itself always propagates and the function never runs twice.
    """

    def decorator(func: F) -> F:
        import inspect

        def _traced() -> Any:
            if _backend is None:
                return func
            try:
                return _backend.observe(func, name=name, span_type=span_type, tags=tags)
            except Exception:
                return func

        if inspect.iscoroutinefunction(func):

            @wraps(func)
            async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                return await _traced()(*args, **kwargs)

            return async_wrapper  # type: ignore[return-value]

        @wraps(func)
        def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
            return _traced()(*args, **kwargs)

        return sync_wrapper  # type: ignore[return-value]

    return decorator
