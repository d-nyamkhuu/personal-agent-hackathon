"""Persistent Streamable HTTP MCP server exposing CancelGuard tools to the Codex SDK.

Tools provided:
  - Browser (Notte + Vault, lazy-opened): browser_open, browser_observe, browser_goto,
    browser_click, browser_fill, browser_select, browser_fill_form, browser_wait, browser_scroll
  - Email (Primitive): primitive_list_emails, primitive_search_emails, primitive_get_email,
    primitive_send_email, primitive_reply_to_email, primitive_await_reply
  - Chat & Trust (Photon): send_user_update, request_approval, get_links, submit_final_report
  - Catalog: find_site

Every click is screened by `trust.classify_action_risk` before it runs (see `_guard_browser_action`).
"""

from __future__ import annotations

import json
import re
import logging
import queue
import socket
import threading
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Iterator

from .browser import BROWSER_TOOLS_SPEC, BrowserSession, BrowserSessionInfo, same_site, shorten_live_url
from .catalog import lookup_site
from .config import AgentConfig
from .primitive_client import PRIMITIVE_TOOLS_SPEC, PrimitiveEmailClient
from .tracing import capture_trace_context, observe_span, update_span, use_trace_context
from .catalog import credentials_for_url, find_sites
from .trust import (
    AgentStateStore,
    FeeLimits,
    approval_covers,
    classify_chore_risk,
    check_fee_limits,
    classify_action_risk,
    find_money_amounts,
    verify_fee_on_page,
)

logger = logging.getLogger("agent.tools")
MCP_PROTOCOL_VERSION = "2025-03-26"

ApprovalHandler = Callable[[dict[str, Any]], dict[str, Any]]
LoginHandler = Callable[[dict[str, Any]], dict[str, Any]]
UpdateHandler = Callable[[str], None]


def _build_mcp_tools_schema() -> list[dict[str, Any]]:
    extra: list[dict[str, Any]] = [
        {
            "name": "browser_open",
            "description": (
                "Open a Notte cloud browser session at `url` and automatically load any saved login "
                "credentials for `site_id` into Notte Vault (use `{{VAULT_USERNAME}}` and `{{VAULT_PASSWORD}}`). "
                "Returns the initial page observation and any learned lessons for that site. "
                "Only call when the user asks to open, check, downgrade, or cancel a site."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "Full http(s) URL to open."},
                    "site_id": {"type": "string", "description": "Optional catalog site_id (e.g. '41-worksuite-trial')."},
                },
                "required": ["url"],
            },
        },
        {
            "name": "send_user_update",
            "description": (
                "Send a short progress update to the user while running a multi-step browser task. "
                "Do not include Notte or TraceRoot URLs unless asked."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {"message": {"type": "string"}},
                "required": ["message"],
            },
        },
        {
            "name": "request_approval",
            "description": (
                "Pause and ask the user for YES/NO approval over live chat before paying ANY cancellation fee, "
                "accepting credit-only forfeiture, or confirming a destructive/irreversible consequence."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "site_id": {"type": "string"},
                    "action": {"type": "string", "description": "Short label of the charged or destructive action."},
                    "amount_usd": {"type": "number", "description": "Exact fee in USD (0 if non-monetary)."},
                    "reason": {"type": "string", "description": "Plain-English explanation for the user."},
                    "owner_request_quote": {
                        "type": "string",
                        "description": (
                            "Only when the user's own request already asks for exactly this action (e.g. 'cancel my DogBox "
                            "membership'): their words, verbatim. The server checks the quote against the request and records "
                            "the approval without messaging them. Ignored above the approval limit, where the user is always asked."
                        ),
                    },
                },
                "required": ["action", "amount_usd", "reason"],
            },
        },
        {
            "name": "request_manual_login",
            "description": (
                "Pause the live Notte cloud browser and send the user a short interactive live-view link "
                "so they can sign in manually (username/password, SSO, passkey, 2FA, or CAPTCHA) when no "
                "saved Notte Vault credentials exist. Waits until the user replies DONE (or CANCEL) and "
                "returns the freshly observed page."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "site_name": {"type": "string", "description": "Human-friendly site or service name."},
                    "reason": {"type": "string", "description": "Short note on what the user needs to do (e.g. 'Sign in to your account')."},
                },
                "required": ["site_name", "reason"],
            },
        },
        {
            "name": "find_site",
            "description": (
                "Search the user's known subscription sites by brand name, site_id, or keyword. "
                "Returns matching `brand`, `site_id`, and `url`. Pass an empty query to list every known site."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {"query": {"type": "string", "description": "Brand name or keyword, e.g. 'streamvault'."}},
            },
        },
        {
            "name": "get_links",
            "description": "Return the latest Notte browser URL and TraceRoot trace/session URLs when the user asks.",
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "submit_final_report",
            "description": "Record the structured final outcome of a cancellation attempt for tracing and self-learning.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "site_id": {"type": "string"},
                    "outcome": {"type": "string", "enum": ["cancelled", "downgraded", "completed", "declined_by_user", "blocked"]},
                    "confirmation_code": {"type": "string"},
                    "summary": {"type": "string"},
                    "items": {
                        "type": "array",
                        "description": (
                            "One entry per thing the user asked for. status: done | not_done | blocked | asked_user. "
                            "evidence: where you verified it (confirmation number, email or page you checked)."
                        ),
                        "items": {
                            "type": "object",
                            "properties": {
                                "request": {"type": "string"},
                                "status": {"type": "string", "enum": ["done", "not_done", "blocked", "asked_user"]},
                                "evidence": {"type": "string"},
                            },
                            "required": ["request", "status"],
                        },
                    },
                },
                "required": ["outcome", "summary"],
            },
        },
    ]
    for spec in (*BROWSER_TOOLS_SPEC, *PRIMITIVE_TOOLS_SPEC):
        fn = spec["function"]
        extra.append({"name": fn["name"], "description": fn["description"], "inputSchema": fn["parameters"]})
    return extra


MCP_TOOLS = _build_mcp_tools_schema()


class _BrowserWorker:
    """Single dedicated thread for Playwright's sync API (avoids greenlet cross-thread errors)."""

    def __init__(self) -> None:
        self._q: queue.Queue[tuple[Callable[[], Any], queue.Queue[tuple[bool, Any]]] | None] = queue.Queue()
        self._thread = threading.Thread(target=self._loop, name="notte-playwright", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while True:
            item = self._q.get()
            if item is None:
                break
            fn, reply_q = item
            try:
                reply_q.put((True, fn()))
            except BaseException as exc:
                reply_q.put((False, exc))

    def call(self, fn: Callable[[], Any]) -> Any:
        ctx = capture_trace_context()

        def _wrapped() -> Any:
            with use_trace_context(ctx):
                return fn()

        reply_q: queue.Queue[tuple[bool, Any]] = queue.Queue(maxsize=1)
        self._q.put((_wrapped, reply_q))
        ok, val = reply_q.get()
        if not ok:
            raise val
        return val

    def shutdown(self) -> None:
        self._q.put(None)
        self._thread.join(timeout=5.0)


def _norm_words(text: str) -> str:
    text = text.replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    return " ".join(re.findall(r"[a-z0-9$.,'/-]+", text.lower()))


_GENERIC_WORDS = frozenset(
    "the and for with that this from your you my our all any every everything anything something tied old new "
    "please cancel cancelling cancellation stop end close remove delete pay paid payment book booking dispute "
    "subscription subscriptions membership account accounts service services plan plans thing things stuff "
    "address move moved moving don't dont use used using unused want need just also them those these it its new now".split()
)


def _content_words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) >= 3 and w not in _GENERIC_WORDS}


def quote_names_target(quote: str, target: str) -> bool:
    """True if the quote names what is being acted on (shares a specific word with the action / site).

    "cancel my DogBox membership" names DogBox; "Cancel everything tied to my old address" names nothing,
    so it cannot authorize cancelling one specific policy on Kai's behalf.
    """
    q, t = _content_words(quote), _content_words(target)
    # Brands are often one word for several ("dog food box" -> DogBox), so a word inside a target word counts.
    return any(a == b or (len(a) >= 3 and a in b) or (len(b) >= 3 and b in a) for a in q for b in t)


def quote_in_request(quote: str, request_text: str) -> bool:
    """True if `quote` (>= 3 words) appears verbatim, modulo case/punctuation spacing, in the user's request."""
    q = _norm_words(quote)
    return len(q.split()) >= 3 and bool(request_text) and q in _norm_words(request_text)


@dataclass
class TurnContext:
    """Mutable per-turn state bound while Codex executes one user turn."""

    space_id: str
    channel: str
    approval_handler: ApprovalHandler | None = None
    login_handler: LoginHandler | None = None
    update_handler: UpdateHandler | None = None
    parent_trace_context: Any = None
    links: dict[str, str] = field(default_factory=dict)
    site_id: str = "chat"
    last_page_text: str = ""
    browser_info: BrowserSessionInfo | None = None
    trajectory: list[dict[str, Any]] = field(default_factory=list)
    final_report: dict[str, Any] | None = None
    approvals: list[dict[str, Any]] = field(default_factory=list)
    report_handler: Callable[[dict[str, Any]], None] | None = None
    request_text: str = ""
    report_rejections: int = 0


class CancelGuardToolsServer:
    """Persistent localhost Streamable HTTP MCP server shared across Codex turns."""

    def __init__(
        self,
        config: AgentConfig,
        *,
        state_store: AgentStateStore | None = None,
        primitive_client: PrimitiveEmailClient | None = None,
    ) -> None:
        self.config = config
        self.state_store = state_store or AgentStateStore()
        self.limits = FeeLimits.from_env()
        self._owns_primitive = primitive_client is None
        self._primitive = primitive_client or PrimitiveEmailClient(config.primitive)

        self._worker = _BrowserWorker()
        self._lock = threading.Lock()
        self._browser: BrowserSession | None = None
        self._active: TurnContext | None = None
        self._session_id = f"mcp_{uuid.uuid4().hex[:12]}"
        self._httpd: ThreadingHTTPServer | None = None
        self._server_thread: threading.Thread | None = None
        self.port: int = 0
        # Bench mode drops tools that have no counterpart there (Primitive email, manual live login, Notte/TraceRoot links).
        self.tools = (
            [t for t in MCP_TOOLS if not t["name"].startswith("primitive_") and t["name"] not in ("get_links", "request_manual_login")]
            if config.mode == "pab"
            else list(MCP_TOOLS)
        )

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/mcp"

    def start(self) -> str:
        """Bind and start the localhost MCP HTTP server (idempotent)."""
        if self._httpd is not None:
            return self.url

        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt: str, *args: Any) -> None:
                logger.debug("MCP HTTP: " + fmt, *args)

            def _send_json(self, status: int, payload: dict[str, Any]) -> None:
                raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Mcp-Protocol-Version", MCP_PROTOCOL_VERSION)
                self.send_header("Mcp-Session-Id", server._session_id)
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                if self.path == "/health":
                    self._send_json(200, {"ok": True})
                    return
                self.send_response(405)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_DELETE(self) -> None:
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_POST(self) -> None:
                if self.path != "/mcp":
                    self._send_json(404, {"error": "Not found"})
                    return
                length = int(self.headers.get("Content-Length") or 0)
                try:
                    body = json.loads((self.rfile.read(length) if length > 0 else b"{}").decode("utf-8"))
                except json.JSONDecodeError:
                    self._send_json(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
                    return

                method = body.get("method")
                req_id = body.get("id")
                params = body.get("params") or {}

                if req_id is None and str(method).startswith("notifications/"):
                    self.send_response(202)
                    self.send_header("Mcp-Protocol-Version", MCP_PROTOCOL_VERSION)
                    self.send_header("Mcp-Session-Id", server._session_id)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if method == "ping":
                    self._send_json(200, {"jsonrpc": "2.0", "id": req_id, "result": {}})
                    return
                if method == "initialize":
                    self._send_json(
                        200,
                        {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "result": {
                                "protocolVersion": MCP_PROTOCOL_VERSION,
                                "capabilities": {"tools": {"listChanged": False}},
                                "serverInfo": {"name": "cancelguard", "version": "2.0.0"},
                            },
                        },
                    )
                    return
                if method == "tools/list":
                    self._send_json(200, {"jsonrpc": "2.0", "id": req_id, "result": {"tools": server.tools}})
                    return
                if method == "tools/call":
                    name = str(params.get("name") or "")
                    args = params.get("arguments") or {}
                    try:
                        ctx = server._active
                        parent_ctx = ctx.parent_trace_context if ctx else None
                        with use_trace_context(parent_ctx):
                            res, shot_b64 = server.dispatch(name, args)
                        content: list[dict[str, Any]] = [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}]
                        if shot_b64:
                            content.append({"type": "image", "data": shot_b64, "mimeType": "image/jpeg"})
                        self._send_json(200, {"jsonrpc": "2.0", "id": req_id, "result": {"content": content, "isError": False}})
                    except Exception as exc:
                        self._send_json(
                            200,
                            {
                                "jsonrpc": "2.0",
                                "id": req_id,
                                "result": {"content": [{"type": "text", "text": json.dumps({"error": str(exc)})}], "isError": True},
                            },
                        )
                    return
                self._send_json(200, {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Unknown method {method}"}})

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            self.port = int(s.getsockname()[1])

        self._httpd = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self._httpd.daemon_threads = True
        self._server_thread = threading.Thread(target=self._httpd.serve_forever, name=f"cancelguard-mcp-{self.port}", daemon=True)
        self._server_thread.start()
        logger.info("CancelGuard MCP server listening at %s", self.url)
        return self.url

    @contextmanager
    def turn_context(self, ctx: TurnContext) -> Iterator[TurnContext]:
        """Bind a TurnContext for the duration of one Codex turn and close any opened browser afterward."""
        self._active = ctx
        try:
            yield ctx
        finally:
            self._close_browser()
            self._active = None

    def _close_browser(self) -> None:
        if self._browser is not None:
            b = self._browser
            self._browser = None
            try:
                self._worker.call(b.close)
            except Exception:
                pass

    def _open_browser(self, url: str, site_id: str, ctx: TurnContext) -> tuple[dict[str, Any], str | None]:
        if self.config.mode == "pab":
            return self._open_multi_site(url, ctx)
        self._close_browser()
        entry = lookup_site(self.config, site_id=site_id, url=url)
        resolved_sid = entry.site_id if entry else (site_id.strip() or "custom")
        creds: dict[str, str] | None = None
        # Only hand over saved credentials when the URL being opened belongs to that site's own origin,
        # and bind them to the catalog URL (not the model-supplied one) so vault fills are origin-checked.
        if entry and entry.credentials and same_site(url, entry.url):
            c: dict[str, str] = {}
            if entry.credentials.get("username") or entry.credentials.get("email"):
                c["username"] = str(entry.credentials.get("username") or entry.credentials.get("email"))
            if entry.credentials.get("password"):
                c["password"] = str(entry.credentials["password"])
            creds = c or None

        browser = BrowserSession(
            self.config.notte,
            backend=self.config.browser.backend,
            vision=self.config.llm.vision,
            credentials=creds,
            credential_url=entry.url if (entry and creds) else "",
        )
        info: BrowserSessionInfo = self._worker.call(lambda: browser.start(initial_url=url))
        self._browser = browser
        ctx.browser_info = info
        ctx.site_id = resolved_sid

        short_notte = getattr(info, "console_url", None) or info.viewer_url or ""
        ctx.links["site_id"] = resolved_sid
        live_viewer = getattr(info, "embed_url", None) or getattr(info, "viewer_url", None)
        if live_viewer:
            ctx.links["notte_embed_url"] = str(live_viewer)
        if short_notte:
            ctx.links["notte_url"] = short_notte

        obs, shot_b64 = self._worker.call(lambda: browser.execute_tool("browser_observe", {}))
        if isinstance(obs, dict) and obs.get("text"):
            ctx.last_page_text = str(obs["text"])

        return (
            {
                "ok": True,
                "site_id": resolved_sid,
                "backend": info.backend,
                "session_id": info.session_id,
                "notte_url": short_notte,
                "has_vault_credentials": bool(creds),
                "credential_hint": (
                    "Credentials loaded into Notte Vault. Pass `{{VAULT_USERNAME}}` and `{{VAULT_PASSWORD}}`."
                    if creds
                    else "No catalog credentials stored for this URL."
                ),
                "prior_lessons": self.state_store.lessons_for(resolved_sid),
                "observation": obs,
            },
            shot_b64,
        )

    def _open_multi_site(self, url: str, ctx: TurnContext) -> tuple[dict[str, Any], str | None]:
        """One browser session for the whole turn; credentials resolve per page host at fill time."""
        if self._browser is None:
            browser = BrowserSession(
                self.config.notte,
                backend=self.config.browser.backend,
                vision=self.config.llm.vision,
                credential_lookup=lambda page_url: credentials_for_url(self.config, page_url),
            )
            info: BrowserSessionInfo = self._worker.call(lambda: browser.start(initial_url=url))
            self._browser = browser
            ctx.browser_info = info
            obs, shot_b64 = self._worker.call(lambda: browser.execute_tool("browser_observe", {}))
        else:
            b = self._browser
            out, shot_b64 = self._worker.call(lambda: b.execute_tool("browser_goto", {"url": url}))
            obs = out.get("observation") if isinstance(out, dict) else out
        if isinstance(obs, dict) and obs.get("text"):
            ctx.last_page_text = str(obs["text"])
        creds = credentials_for_url(self.config, url)
        return (
            {
                "ok": True,
                "url": url,
                "has_vault_credentials": bool(creds),
                "credential_hint": (
                    "Saved login for this site: fill `{{VAULT_USERNAME}}` / `{{VAULT_PASSWORD}}` "
                    f"(other fields: {', '.join('{{VAULT_' + k.upper() + '}}' for k in sorted(creds) if k not in ('username', 'password'))})."
                    if creds
                    else "No saved login for this site."
                ),
                "observation": obs,
            },
            shot_b64,
        )

    def dispatch(self, name: str, args: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
        ctx = self._active or TurnContext(space_id="default", channel="cli")
        shot_b64: str | None = None

        if name == "browser_open":
            url = str(args.get("url") or "").strip()
            out, shot_b64 = (
                self._open_browser(url, str(args.get("site_id") or ""), ctx) if url else ({"error": "url is required"}, None)
            )
        elif name == "send_user_update":
            msg = str(args.get("message") or "").strip()
            if msg and ctx.update_handler:
                ctx.update_handler(msg)
            out = {"ok": True, "sent": bool(msg)}
        elif name == "get_links":
            raw_live = ctx.links.get("notte_embed_url") or ""
            short_live = ctx.links.get("notte_short_url") or (shorten_live_url(raw_live) if raw_live else "")
            if short_live:
                ctx.links["notte_short_url"] = short_live
            out = {
                "site_id": ctx.links.get("site_id") or ctx.site_id,
                "notte_url": short_live or ctx.links.get("notte_url") or "",
                "trace_url": ctx.links.get("trace_url") or "",
                "session_url": ctx.links.get("session_url") or "",
            }
        elif name == "request_manual_login":
            out, shot_b64 = self._run_manual_login(args, ctx)
        elif name == "find_site":
            out = {"sites": find_sites(self.config, str(args.get("query") or ""))}
        elif name.startswith("browser_"):
            blocked = self._guard_browser_action(name, args, ctx) if self._browser is not None else None
            if blocked is not None:
                out = blocked
            elif self._browser is None:
                if name == "browser_goto" and args.get("url"):
                    out, shot_b64 = self._open_browser(str(args["url"]), "", ctx)
                else:
                    out = {"error": "Browser is not open yet. Call browser_open(url, site_id) first."}
            else:
                b = self._browser
                out, shot_b64 = self._worker.call(lambda: b.execute_tool(name, args))
                obs = out.get("observation") if isinstance(out, dict) else None
                if isinstance(obs, dict) and obs.get("text"):
                    ctx.last_page_text = str(obs["text"])
                elif isinstance(out, dict) and out.get("text"):
                    ctx.last_page_text = str(out["text"])
        elif name.startswith("primitive_"):
            out = self._run_primitive(name, args)
        elif name == "request_approval":
            out = self._run_approval(args, ctx)
        elif name == "submit_final_report":
            out = self._record_report(args, ctx)
        else:
            out = {"error": f"Unknown tool: {name}"}

        safe_args = {k: ("***REDACTED***" if "pass" in k.lower() else v) for k, v in args.items()}
        with self._lock:
            ctx.trajectory.append(
                {"step": len(ctx.trajectory) + 1, "tool": name, "args": safe_args, "output_preview": json.dumps(out, ensure_ascii=False)[:400]}
            )
        return out, shot_b64

    def _guard_browser_action(self, name: str, args: dict[str, Any], ctx: TurnContext) -> dict[str, Any] | None:
        """Refuse clicks on risky controls unless an approval in this turn covers them.

        This runs in the tools server, so it holds even if the model never calls `request_approval`.
        """
        refs: list[str] = []
        if name == "browser_click" and args.get("ref"):
            refs.append(str(args["ref"]))
        elif name == "browser_fill_form":
            refs.extend(str(a.get("ref")) for a in (args.get("actions") or []) if a.get("op") == "click" and a.get("ref"))
            if args.get("submit_ref"):
                refs.append(str(args["submit_ref"]))
        if not refs or self._browser is None:
            return None

        elements = getattr(self._browser, "_last_elements_by_ref", {}) or {}
        page_url = self._current_page_url()
        for ref in refs:
            risk = classify_action_risk(elements.get(ref), page_text=ctx.last_page_text)
            if risk is None and self.config.mode == "pab":
                risk = classify_chore_risk(elements.get(ref))
            if risk is None or approval_covers(risk, ctx.approvals, page_url=page_url) or self._below_gate_threshold(risk, ctx):
                continue
            return self._record_guard_block(ref, risk, ctx)
        return None

    def _current_page_url(self) -> str:
        page = getattr(self._browser, "page", None) if self._browser is not None else None
        try:
            return str(getattr(page, "url", "") or "")
        except Exception:
            return ""

    def _below_gate_threshold(self, risk: Any, ctx: TurnContext) -> bool:
        """Small payments skip the gate when the user's rules only require asking above a threshold."""
        floor = self.config.gate_min_amount_usd
        if floor <= 0 or not risk.monetary:
            return False
        amount = risk.amount_usd
        if amount <= 0:
            # "Pay now" with no amount on the button: judge by the largest one-time amount on the page.
            page_amounts = find_money_amounts(ctx.last_page_text, skip_recurring=True)
            if not page_amounts:
                return False
            amount = max(page_amounts)
        return amount <= floor

    @observe_span(name="trust.action_gate", span_type="guardrail")
    def _record_guard_block(self, ref: str, risk: Any, ctx: TurnContext) -> dict[str, Any]:
        res = {
            "error": "blocked_by_guardrail",
            "ref": ref,
            "reason": risk.reason,
            "required_amount_usd": risk.amount_usd,
            "message": (
                "This control looks like it charges money or cannot be undone, and no approval in this turn covers it. "
                "If it is truly needed for the user's request, call request_approval with the exact amount shown on the page "
                "(0 if non-monetary) and the consequence, then retry. If the user's own request already asked for this "
                "exact action and no money above their approval limit is involved, pass their words as "
                "`owner_request_quote` instead of waiting on a reply. If the user denies, stop."
            ),
        }
        update_span(input={"ref": ref, "site_id": ctx.site_id}, output=res)
        return res

    @observe_span(name="primitive.tool", span_type="tool")
    def _run_primitive(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        update_span(name=f"primitive.{name}", input=args)
        try:
            if name == "primitive_list_emails":
                res = self._primitive.list_emails(
                    limit=int(args.get("limit") or 10),
                    search=args.get("search") or None,
                    full=bool(args.get("full", False)),
                )
            elif name == "primitive_search_emails":
                res = self._primitive.search_emails(
                    q=str(args.get("query") or args.get("q") or ""),
                    limit=int(args.get("limit") or 10),
                )
            elif name == "primitive_get_email":
                res = self._primitive.get_email(str(args.get("email_id") or ""))
            elif name == "primitive_send_email":
                res = self._primitive.send_email(
                    to=str(args.get("to") or ""),
                    subject=str(args.get("subject") or ""),
                    body_text=str(args.get("body_text") or ""),
                    await_reply=bool(args.get("await_reply", False)),
                )
            elif name == "primitive_reply_to_email":
                res = self._primitive.reply_to_email(
                    email_id=str(args.get("email_id") or ""),
                    body_text=str(args.get("body_text") or ""),
                    await_reply=bool(args.get("await_reply", False)),
                )
            elif name == "primitive_await_reply":
                res = self._primitive.await_reply(
                    str(args.get("email_id") or ""),
                    wait_seconds=int(args.get("wait_seconds") or 15),
                )
            else:
                res = {"error": f"Unknown primitive tool: {name}"}
        except Exception as exc:
            res = {"error": str(exc)}
        update_span(output=res)
        return res

    @observe_span(name="trust.request_approval", span_type="guardrail")
    def _run_approval(self, args: dict[str, Any], ctx: TurnContext) -> dict[str, Any]:
        site_id = str(args.get("site_id") or ctx.site_id or "subscription")
        action = str(args.get("action") or "Confirm action")
        amount = float(args.get("amount_usd") or 0.0)
        reason = str(args.get("reason") or "")
        update_span(input={"site_id": site_id, "action": action, "amount_usd": amount, "reason": reason})

        spent = self.state_store.spent_today_usd()
        ok, limit_err = check_fee_limits(amount, spent_today_usd=spent, limits=self.limits)
        if not ok:
            self.state_store.record_approval(
                site_id=site_id, action=action, amount_usd=amount, reason=reason, approved=False, channel=ctx.channel, user_reply=limit_err or ""
            )
            res = {"approved": False, "status": "blocked_by_limit", "message": limit_err}
            update_span(output=res)
            return res

        mismatch = verify_fee_on_page(ctx.last_page_text, amount)
        if mismatch and self.config.mode == "pab":
            # Chores pay amounts from invoices and emails, not just the open page: ask the owner anyway and say so.
            # The click gate still blocks any click whose on-page amount exceeds what they approve.
            reason = f"{reason} (Note: this amount is not shown on the page currently open.)".strip()
            mismatch = None
        if mismatch:
            self.state_store.record_approval(
                site_id=site_id, action=action, amount_usd=amount, reason=reason, approved=False, channel=ctx.channel, user_reply=mismatch
            )
            res = {
                "approved": False,
                "status": "fee_not_on_page",
                "message": f"{mismatch} Re-observe the page and request approval for the exact amount it shows.",
            }
            update_span(output=res)
            return res

        quote = str(args.get("owner_request_quote") or "").strip()
        if (
            quote
            and amount <= self.config.gate_min_amount_usd
            and quote_in_request(quote, ctx.request_text)
            and quote_names_target(quote, f"{action} {site_id}")
        ):
            ctx.approvals.append({"approved": True, "amount_usd": amount, "action": action, "source": "owner_request", "page_url": self._current_page_url()})
            note = f"Authorized by the user's own request: \"{quote}\""
            self.state_store.record_approval(
                site_id=site_id, action=action, amount_usd=amount, reason=reason, approved=True, channel=ctx.channel, user_reply=note
            )
            res = {"approved": True, "status": "authorized_by_request", "user_reply": note}
            update_span(output=res)
            return res

        payload = {
            "request_id": f"apr_{uuid.uuid4().hex[:10]}",
            "site_id": site_id,
            "action": action,
            "amount_usd": amount,
            "reason": reason,
        }
        if ctx.approval_handler is None:
            decision = {"approved": False, "status": "no_handler", "user_reply": "No live user channel attached."}
        else:
            decision = ctx.approval_handler(payload)

        approved = bool(decision.get("approved"))
        ctx.approvals.append({"approved": approved, "amount_usd": amount, "action": action, "page_url": self._current_page_url()})
        self.state_store.record_approval(
            site_id=site_id,
            action=action,
            amount_usd=amount,
            reason=reason,
            approved=approved,
            channel=ctx.channel,
            user_reply=str(decision.get("user_reply") or ""),
        )
        res = {"approved": approved, "status": decision.get("status") or ("approved" if approved else "denied"), "user_reply": decision.get("user_reply") or ""}
        if res["status"] == "unclear":
            # A reply that is neither yes nor no often carries an instruction ("pay the usual account, not the new one").
            # Nothing is approved; the agent may act on what the reply says and ask again for the exact action.
            res["status"] = "reply_needs_followup"
            res["message"] = (
                "The user replied but did not approve this request. Read the reply: if it tells you what to do instead, "
                "do that, and if that action needs approval, call request_approval again for exactly that action and amount. "
                "If the reply is a refusal or you cannot tell, stop and report."
            )
        update_span(output=res)
        return res

    @observe_span(name="trust.request_manual_login", span_type="guardrail")
    def _run_manual_login(self, args: dict[str, Any], ctx: TurnContext) -> tuple[dict[str, Any], str | None]:
        site_name = str(args.get("site_name") or ctx.site_id or "this site").strip()
        reason = str(args.get("reason") or "Sign in to your account").strip()
        update_span(input={"site_name": site_name, "reason": reason})

        if self._browser is None or ctx.browser_info is None:
            res = {"completed": False, "status": "no_browser", "error": "Call browser_open(url) before request_manual_login."}
            update_span(output=res)
            return res, None

        raw_live = getattr(ctx.browser_info, "embed_url", None) or getattr(ctx.browser_info, "viewer_url", None) or ""
        short_live = ctx.links.get("notte_short_url") or shorten_live_url(raw_live)
        if short_live:
            ctx.links["notte_short_url"] = short_live
            ctx.links["notte_url"] = short_live
        live_url = short_live or ctx.links.get("notte_url") or ""

        if not live_url:
            res = {"completed": False, "status": "no_live_url", "error": "No interactive Notte live-view URL is available for this session."}
            update_span(output=res)
            return res, None

        if ctx.login_handler is None:
            res = {"completed": False, "status": "no_handler", "user_reply": "No live user channel attached."}
            update_span(output=res)
            return res, None

        decision = ctx.login_handler(
            {
                "request_id": f"login_{uuid.uuid4().hex[:10]}",
                "site_name": site_name,
                "reason": reason,
                "live_url": live_url,
            }
        )
        completed = bool(decision.get("completed"))
        if not completed:
            res = {
                "completed": False,
                "status": str(decision.get("status") or "cancelled"),
                "user_reply": str(decision.get("user_reply") or ""),
            }
            update_span(output=res)
            return res, None

        b = self._browser
        obs, shot_b64 = self._worker.call(lambda: b.execute_tool("browser_observe", {}))
        if isinstance(obs, dict) and obs.get("text"):
            ctx.last_page_text = str(obs["text"])
        res = {
            "completed": True,
            "status": "completed",
            "user_reply": str(decision.get("user_reply") or "DONE"),
            "observation": obs,
        }
        update_span(output={"completed": True, "url": obs.get("url") if isinstance(obs, dict) else ""})
        return res, shot_b64

    @observe_span(name="agent.submit_final_report", span_type="tool")
    def _check_report_items(self, args: dict[str, Any], ctx: TurnContext) -> str | None:
        """Bench mode: the report must account for every part of the request, with evidence for each "done" item."""
        items = [i for i in (args.get("items") or []) if isinstance(i, dict)]
        if not items:
            return "List each thing the user asked for in `items`, with its status and evidence."
        missing = [
            str(i.get("request") or "?")
            for i in items
            if i.get("status") == "done" and len(str(i.get("evidence") or "").strip()) < 4
        ]
        if missing:
            return "These items are marked done without evidence: " + "; ".join(missing[:6]) + "."
        return None

    def _record_report(self, args: dict[str, Any], ctx: TurnContext) -> dict[str, Any]:
        if self.config.mode == "pab" and ctx.report_rejections < 1:
            problem = self._check_report_items(args, ctx)
            if problem:
                ctx.report_rejections += 1
                res = {
                    "ok": False,
                    "error": "report_incomplete",
                    "message": (
                        f"{problem} Before reporting, re-read the user's request and check each part against the site, "
                        "email or calendar (dates, amounts, partial payments already made, people or items to include or "
                        "leave out). Finish any part you can, then call submit_final_report again. Nothing was sent yet."
                    ),
                    "user_request": ctx.request_text[:2000],
                }
                update_span(input={"items": args.get("items")}, output=res)
                return res
        report = {
            "site_id": str(args.get("site_id") or ctx.site_id),
            "outcome": str(args.get("outcome") or "blocked"),
            "confirmation_code": str(args.get("confirmation_code") or "").strip(),
            "summary": str(args.get("summary") or "").strip(),
            "items": [i for i in (args.get("items") or []) if isinstance(i, dict)],
        }
        update_span(input=report, output={"ok": True, "outcome": report["outcome"]})
        ctx.final_report = report
        if ctx.report_handler is not None:
            ctx.report_handler(report)
        return {"ok": True, "outcome": report["outcome"]}

    def close(self) -> None:
        self._close_browser()
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except Exception:
                pass
            self._httpd = None
        self._worker.shutdown()
        if self._owns_primitive:
            try:
                self._primitive.close()
            except Exception:
                pass
