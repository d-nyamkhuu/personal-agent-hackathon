"""Browser tools for CancelGuard: Playwright over a pluggable `BrowserProvider`.

Providers: `NotteBrowserProvider` (Notte cloud browser: REST `POST /sessions/start`, then Playwright
over CDP, with a live view) and `LocalChromiumProvider` (headless Chromium here). `BrowserSession`
runs the same tool suite on either:
  - `browser_observe` (OBSERVE_JS_V4_VIEWPORT by default: viewport/modal-scoped elements, <summary> state, scrollables + optional JPEG screenshot; `full_page=true` uses the full-page observer)
  - `browser_goto`
  - `browser_click` (auto-returns fresh observation)
  - `browser_fill`
  - `browser_select`
  - `browser_fill_form` (batched fill/click/select + optional submit_ref + fresh observation)
  - `browser_wait` (1-15s wait for countdown/video unlocks + fresh observation)
  - `browser_scroll` (page or scrollable container ref S1..Sn + fresh observation)
"""

from __future__ import annotations

import base64
import logging
import shutil
from dataclasses import dataclass
import re
from typing import Any, Callable, Protocol
from urllib.parse import urlsplit

import httpx

from .config import DEFAULT_NOTTE_API_URL, NotteConfig
from .observe_js import OBSERVE_JS_V4_VIEWPORT
from .tracing import observe_span, update_span

logger = logging.getLogger("agent.browser")

OBSERVE_JS_V2 = r"""
() => {
  const nodes = [...document.querySelectorAll('a, button, summary, input, select, textarea, [role="button"]')];
  const visible = [];
  let idx = 0;
  for (const el of nodes) {
    const type = (el.getAttribute('type') || '').toLowerCase();
    if (el.tagName === 'INPUT' && type === 'hidden') continue;
    const closedDetails = el.closest('details:not([open])');
    if (closedDetails && !el.closest('summary')) continue;
    const rect = el.getBoundingClientRect();
    const cs = window.getComputedStyle(el);
    if (rect.width === 0 && rect.height === 0) continue;
    if (cs.display === 'none' || cs.visibility === 'hidden') continue;
    idx += 1;
    const ref = 'E' + idx;
    el.setAttribute('data-dcb-ref', ref);
    const tag = el.tagName.toLowerCase();
    let label = (
      el.getAttribute('aria-label') ||
      (el.labels && el.labels[0] ? el.labels[0].innerText : '') ||
      el.innerText ||
      el.getAttribute('value') ||
      el.getAttribute('placeholder') ||
      el.getAttribute('name') ||
      ''
    ).replace(/\s+/g, ' ').trim().slice(0, 120);
    const item = {
      ref,
      tag,
      type: type || undefined,
      name: el.getAttribute('name') || undefined,
      label,
      disabled: Boolean(el.disabled || el.getAttribute('aria-disabled') === 'true'),
      href: el.getAttribute('href') || undefined,
      checked: (type === 'radio' || type === 'checkbox') ? Boolean(el.checked) : undefined,
      value: (tag === 'input' && type !== 'password') ? (el.value || '') : undefined,
      style: {
        bg: cs.backgroundColor,
        color: cs.color,
        fontSize: cs.fontSize,
      },
    };
    if (tag === 'select') {
      item.options = [...el.options].map(o => ({ value: o.value, text: o.text.trim() }));
    }
    if (tag === 'summary') {
      const parent = el.closest('details');
      item.expanded = Boolean(parent && parent.open);
    }
    visible.push(item);
  }
  const scrollable = [];
  let sidx = 0;
  for (const el of document.querySelectorAll('div, section, article, textarea')) {
    const cs = window.getComputedStyle(el);
    if ((cs.overflowY === 'auto' || cs.overflowY === 'scroll') && el.scrollHeight > el.clientHeight + 20) {
      sidx += 1;
      const sref = 'S' + sidx;
      el.setAttribute('data-dcb-ref', sref);
      scrollable.push({
        ref: sref,
        id: el.id || undefined,
        scrollTop: Math.round(el.scrollTop),
        scrollHeight: Math.round(el.scrollHeight),
        clientHeight: Math.round(el.clientHeight),
        atBottom: (el.scrollTop + el.clientHeight >= el.scrollHeight - 15),
      });
    }
  }
  return {
    url: window.location.href,
    title: document.title,
    text: (document.body.innerText || '').replace(/\n{3,}/g, '\n\n').trim().slice(0, 6000),
    elements: visible,
    scrollable,
  };
}
"""

BROWSER_TOOLS_SPEC: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "browser_observe",
            "description": (
                "Inspect the current browser page: URL, title, visible text, all interactive elements with refs "
                "(E1, E2, ...), disabled/checked/expanded flags, computed visual styles, and scrollable containers (S1, S2, ...)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "full_page": {
                        "type": "boolean",
                        "description": "Return every element on the page, not just the visible viewport (forms, checkouts).",
                    }
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_goto",
            "description": "Navigate the browser to a URL and return a fresh page observation.",
            "parameters": {
                "type": "object",
                "properties": {"url": {"type": "string"}},
                "required": ["url"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_click",
            "description": (
                "Click an interactive element by its ref from the latest observation (e.g. 'E3'). "
                "Fails if disabled. Automatically returns the updated page observation."
            ),
            "parameters": {
                "type": "object",
                "properties": {"ref": {"type": "string"}},
                "required": ["ref"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_fill",
            "description": "Fill text into an input or textarea by its ref from the latest observation.",
            "parameters": {
                "type": "object",
                "properties": {"ref": {"type": "string"}, "value": {"type": "string"}},
                "required": ["ref", "value"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_select",
            "description": "Select an option in a <select> dropdown by ref and option value or label.",
            "parameters": {
                "type": "object",
                "properties": {"ref": {"type": "string"}, "option": {"type": "string"}},
                "required": ["ref", "option"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_fill_form",
            "description": (
                "Batch multiple form actions on the current page in ONE turn (e.g., check checkboxes, fill inputs/textareas, "
                "select dropdowns, and optionally click submit_ref at the end). Automatically returns the updated page observation."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "actions": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "op": {"type": "string", "enum": ["fill", "click", "select"]},
                                "ref": {"type": "string"},
                                "value": {"type": "string"},
                            },
                            "required": ["op", "ref"],
                            "additionalProperties": False,
                        },
                    },
                    "submit_ref": {
                        "type": "string",
                        "description": "Optional button ref to click after applying all actions above.",
                    },
                },
                "required": ["actions"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_wait",
            "description": (
                "Wait a specified number of seconds (1-15) for a countdown, video timer, or async UI unlock, "
                "then automatically return a fresh page observation."
            ),
            "parameters": {
                "type": "object",
                "properties": {"seconds": {"type": "integer", "minimum": 1, "maximum": 15}},
                "required": ["seconds"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_scroll",
            "description": (
                "Scroll either the main page ('page') or a scrollable container ref listed in observation.scrollable "
                "(e.g. 'S1') to 'bottom', 'top', 'down', or 'up'. Automatically returns a fresh observation after scrolling."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "'page' or a scrollable ref like 'S1'"},
                    "position": {"type": "string", "enum": ["bottom", "top", "down", "up"]},
                },
                "required": ["target", "position"],
                "additionalProperties": False,
            },
        },
    },
]


@dataclass(frozen=True)
class BrowserSessionInfo:
    """Where the running browser lives, as reported by its `BrowserProvider`."""

    session_id: str
    cdp_url: str
    viewer_url: str | None = None  # live view the user can watch or take over (cloud providers)
    embed_url: str | None = None
    profile_id: str | None = None
    vault_id: str | None = None
    backend: str = "notte"
    console_url: str | None = None  # short link to the session in the provider's dashboard


def _site_host(url: str) -> str:
    host = (urlsplit(url or "").hostname or "").lower().rstrip(".")
    return host[4:] if host.startswith("www.") else host


def same_site(url_a: str, url_b: str) -> bool:
    """True when two URLs share a host (ignoring `www.`) or one is a subdomain of the other.

    Used to bind vault credentials to the site they were saved for.
    """
    a, b = _site_host(url_a), _site_host(url_b)
    if not a or not b:
        return False
    return a == b or a.endswith("." + b) or b.endswith("." + a)


VAULT_TOKEN_RE = re.compile(r"\{\{VAULT_([A-Za-z0-9_]+)\}\}")


class VaultOriginError(RuntimeError):
    """Raised when a vault placeholder would be filled on a page outside the credential's site."""


def build_embed_viewer_url(viewer_url: str | None) -> str | None:
    """Return iframe-embeddable interactive Notte live-view URL (matches hackathon boilerplate)."""
    if not viewer_url:
        return None
    sep = "&" if "?" in viewer_url else "?"
    return f"{viewer_url}{sep}mode=embed-minimal&interactive=1"


def shorten_live_url(url: str | None, *, timeout: float = 6.0) -> str:
    """Shorten long JWT-bearing Notte viewer URLs so iMessage never splits them at `.` and renders a preview card."""
    if not url:
        return ""
    # Only shorten long URLs or URLs containing JWT dots in the query/path
    if len(url) < 120 and "jwt=" not in url and "router_cdp=" not in url:
        return url
    try:
        resp = httpx.get("https://tinyurl.com/api-create.php", params={"url": url}, timeout=timeout)
        short = resp.text.strip()
        if resp.status_code == 200 and short.startswith(("http://", "https://")):
            return short
    except Exception as exc:
        logger.debug("URL shortener unavailable (%s); returning original URL", type(exc).__name__)
    return url


class NotteSessionClient:
    """Thin REST client for Notte profiles & cloud browser sessions."""

    def __init__(
        self,
        config: NotteConfig,
        *,
        http_client: httpx.Client | None = None,
        timeout: float = 45.0,
    ) -> None:
        self.config = config
        self._owns_http = http_client is None
        self._http = http_client or httpx.Client(timeout=timeout)

    def close(self) -> None:
        if self._owns_http:
            self._http.close()

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.config.api_key}",
            "Content-Type": "application/json",
        }

    def ensure_profile(self, name: str = "cancelguard-user", existing_profile_id: str | None = None) -> str:
        """Reuse an existing Notte browser profile or create one with 1280x800 viewport config."""
        if not self.config.api_key:
            raise RuntimeError("NOTTE_API_KEY is required to manage Notte browser profiles")
        base = (self.config.api_url or DEFAULT_NOTTE_API_URL).rstrip("/")
        if existing_profile_id:
            try:
                r = self._http.get(f"{base}/profiles/{existing_profile_id}", headers=self._headers())
                if r.status_code == 200:
                    return existing_profile_id
            except Exception:
                pass
        create_resp = self._http.post(f"{base}/profiles", headers=self._headers(), json={"name": name})
        create_resp.raise_for_status()
        profile_id = str(create_resp.json().get("profile_id") or create_resp.json().get("id") or "")
        if not profile_id:
            raise RuntimeError("Notte POST /profiles returned no profile_id")
        try:
            self._http.put(
                f"{base}/profiles/{profile_id}/session-config",
                headers=self._headers(),
                json={"viewport_width": 1280, "viewport_height": 800},
            )
        except Exception as exc:
            logger.debug("Optional Notte profile session-config failed (%s)", type(exc).__name__)
        return profile_id

    def ensure_vault(self, name: str = "cancelguard-vault", existing_vault_id: str | None = None) -> str:
        """Return an existing Notte Vault ID or create one via POST /vaults/create."""
        if not self.config.api_key:
            raise RuntimeError("NOTTE_API_KEY is required to manage Notte vaults")
        if existing_vault_id:
            return existing_vault_id
        base = (self.config.api_url or DEFAULT_NOTTE_API_URL).rstrip("/")
        resp = self._http.get(f"{base}/vaults", headers=self._headers())
        resp.raise_for_status()
        data = resp.json()
        items = data.get("items") if isinstance(data, dict) else (data if isinstance(data, list) else [])
        if items:
            first_id = str(items[0].get("vault_id") or items[0].get("id") or "")
            if first_id:
                return first_id
        create_resp = self._http.post(f"{base}/vaults/create", headers=self._headers(), json={"name": name})
        create_resp.raise_for_status()
        vid = str(create_resp.json().get("vault_id") or create_resp.json().get("id") or "")
        if not vid:
            raise RuntimeError("Notte POST /vaults/create returned no vault_id")
        return vid

    def add_vault_credentials(
        self,
        vault_id: str,
        *,
        url: str,
        username: str = "",
        email: str = "",
        password: str = "",
    ) -> dict[str, Any]:
        """Store login credentials in a Notte Vault programmatically (never exposed to LLM prompts)."""
        if not self.config.api_key:
            raise RuntimeError("NOTTE_API_KEY is required to add Notte vault credentials")
        base = (self.config.api_url or DEFAULT_NOTTE_API_URL).rstrip("/")
        creds: dict[str, str] = {}
        # Notte CredentialsDict requires exactly one of `email` or `username` (never both).
        if email:
            creds["email"] = email
        elif username and "@" in username:
            creds["email"] = username
        elif username:
            creds["username"] = username
        if password:
            creds["password"] = password
        payload = {"url": url, "credentials": creds}
        resp = self._http.post(
            f"{base}/vaults/{vault_id}/credentials",
            headers=self._headers(),
            json=payload,
        )
        resp.raise_for_status()
        return resp.json() if resp.content else {"ok": True}

    def get_vault_credentials(self, vault_id: str, *, url: str) -> dict[str, str]:
        """Fetch stored credentials for a URL from a Notte Vault at fill time."""
        if not self.config.api_key or not vault_id:
            return {}
        base = (self.config.api_url or DEFAULT_NOTTE_API_URL).rstrip("/")
        resp = self._http.get(
            f"{base}/vaults/{vault_id}/credentials",
            headers=self._headers(),
            params={"url": url},
        )
        if resp.status_code != 200:
            return {}
        data = resp.json()
        creds = data.get("credentials") if isinstance(data, dict) and isinstance(data.get("credentials"), dict) else data
        if not isinstance(creds, dict):
            return {}
        return {str(k): str(v) for k, v in creds.items() if v is not None}

    def start_session(
        self,
        *,
        profile_id: str | None = None,
        persist_profile: bool = False,
        vault_id: str | None = None,
        tags: dict[str, str] | None = None,
    ) -> BrowserSessionInfo:
        if not self.config.api_key:
            raise RuntimeError("NOTTE_API_KEY is required to start a Notte cloud browser session")
        base = (self.config.api_url or DEFAULT_NOTTE_API_URL).rstrip("/")
        payload: dict[str, Any] = {
            "browser_type": self.config.browser_type or "chromium",
            "proxies": self.config.proxies,
            "solve_captchas": self.config.solve_captchas,
            "idle_timeout_minutes": self.config.idle_timeout_minutes,
            "max_duration_minutes": self.config.max_duration_minutes,
            "viewport_width": 1280,
            "viewport_height": 800,
        }
        if profile_id:
            payload["profile"] = {"id": profile_id, "persist": persist_profile}
        if vault_id:
            payload["vault_id"] = vault_id
        if tags:
            payload["tags"] = tags
        resp = self._http.post(f"{base}/sessions/start", headers=self._headers(), json=payload)
        resp.raise_for_status()
        data = resp.json()

        session_id = str(data.get("session_id") or data.get("id") or "")
        cdp_url = str(data.get("cdp_url") or data.get("ws_url") or "")
        viewer_url = (
            data.get("viewer_url")
            or data.get("live_view_url")
            or data.get("debug_url")
            or (f"https://console.notte.cc/sessions/{session_id}" if session_id else None)
        )
        if not session_id or not cdp_url:
            raise RuntimeError(f"Notte /sessions/start returned incomplete session payload: {sorted(data.keys())}")

        viewer_str = str(viewer_url) if viewer_url else None
        return BrowserSessionInfo(
            session_id=session_id,
            cdp_url=cdp_url,
            viewer_url=viewer_str,
            embed_url=build_embed_viewer_url(viewer_str),
            profile_id=profile_id,
            vault_id=vault_id,
            backend="notte",
            console_url=f"https://console.notte.cc/sessions/{session_id}",
        )

    def stop_session(self, session_id: str) -> None:
        if not session_id or not self.config.api_key:
            return
        base = (self.config.api_url or DEFAULT_NOTTE_API_URL).rstrip("/")
        try:
            resp = self._http.delete(f"{base}/sessions/{session_id}/stop", headers=self._headers())
            if resp.status_code >= 400 and resp.status_code != 404:
                logger.warning("Notte stop_session returned HTTP %s for %s", resp.status_code, session_id)
        except Exception as exc:
            logger.warning("Notte stop_session failed for %s (%s)", session_id, type(exc).__name__)


VIEWPORT = {"width": 1280, "height": 800}


class BrowserProvider(Protocol):
    """Starts and stops the Chromium that `BrowserSession` drives; everything after launch is plain Playwright.

    Add a provider (Browserbase, Steel, a remote CDP endpoint...) by implementing these two methods
    and choosing it in `BrowserSession._providers`.
    """

    name: str

    def launch(self, playwright: Any, *, vault_id: str | None) -> tuple[Any, Any, Any, BrowserSessionInfo]:
        """Return `(browser, context, page, info)`."""
        ...

    def stop(self, info: BrowserSessionInfo) -> None: ...


class LocalChromiumProvider:
    """Headless Chromium on this machine (benchmarks, development, or when no cloud browser is configured)."""

    name = "local"

    def launch(self, playwright: Any, *, vault_id: str | None) -> tuple[Any, Any, Any, BrowserSessionInfo]:
        launch_kwargs: dict[str, Any] = {"headless": True, "args": ["--no-sandbox"]}
        chrome_path = shutil.which("google-chrome") or shutil.which("chromium")
        if chrome_path:
            launch_kwargs["executable_path"] = chrome_path
        browser = playwright.chromium.launch(**launch_kwargs)
        context = browser.new_context(viewport=VIEWPORT)
        page = context.new_page()
        logger.info("Started local Playwright Chromium session")
        return browser, context, page, BrowserSessionInfo(session_id="local-chromium", cdp_url="", viewer_url=None, backend="local")

    def stop(self, info: BrowserSessionInfo) -> None:
        return None


class NotteBrowserProvider:
    """Notte cloud browser: start a session over REST, then attach Playwright over CDP."""

    name = "notte"

    def __init__(self, client: NotteSessionClient) -> None:
        self._client = client

    def launch(self, playwright: Any, *, vault_id: str | None) -> tuple[Any, Any, Any, BrowserSessionInfo]:
        info = self._client.start_session(vault_id=vault_id)
        try:
            browser = playwright.chromium.connect_over_cdp(info.cdp_url)
            contexts = browser.contexts
            context = contexts[0] if contexts else browser.new_context(viewport=VIEWPORT)
            pages = context.pages
            page = pages[0] if pages else context.new_page()
        except Exception:
            self._client.stop_session(info.session_id)
            raise
        logger.info("Connected to Notte cloud browser (sessionId=%s)", info.session_id)
        return browser, context, page, info

    def stop(self, info: BrowserSessionInfo) -> None:
        self._client.stop_session(info.session_id)


class BrowserSession:
    """The browser tools (observe, click, fill, ...) over a Playwright page from a `BrowserProvider`.

    `backend` is "local", "notte", or "auto" (Notte when an API key is set, else local; a failed
    Notte start falls back to local). Vault placeholders are resolved here, at fill time, only on
    the credential's own site; Notte Vault (when configured) is a credential store, separate from
    which browser runs.
    """

    def __init__(
        self,
        config: NotteConfig,
        *,
        backend: str = "auto",
        vision: bool = True,
        default_timeout_ms: int = 12000,
        notte_client: NotteSessionClient | None = None,
        credentials: dict[str, str] | None = None,
        credential_url: str | None = None,
        observer: str = "v4",
        credential_lookup: Callable[[str], dict[str, str] | None] | None = None,
    ) -> None:
        self.config = config
        self.backend = (backend or "auto").lower()
        self.observer = observer
        # When set, credentials are looked up for whichever site the current page is on (multi-site tasks).
        self._credential_lookup = credential_lookup
        self.vision = vision
        self.default_timeout_ms = default_timeout_ms
        self._notte_client = notte_client or NotteSessionClient(config)
        self._owns_notte_client = notte_client is None
        self._credentials: dict[str, str] = dict(credentials or {})
        self._credential_url: str = credential_url or ""
        self._vault_id: str | None = config.vault_id or None
        self._playwright_cm: Any = None
        self._playwright: Any = None
        self._browser: Any = None
        self._context: Any = None
        self.page: Any = None
        self.session_info: BrowserSessionInfo | None = None
        self._provider: BrowserProvider | None = None
        self._last_elements_by_ref: dict[str, dict[str, Any]] = {}

    def _provision_vault_credentials(self, target_url: str) -> str | None:
        """Store site credentials in Notte Vault programmatically so the LLM never sees plaintext secrets."""
        if not self.config.is_configured:
            return None
        username = self._credentials.get("username") or self._credentials.get("email") or ""
        password = self._credentials.get("password") or ""
        if not (username or password) and not self._vault_id:
            return None
        try:
            vid = self._notte_client.ensure_vault(existing_vault_id=self._vault_id)
            self._vault_id = vid
            cred_url = self._credential_url or target_url
            if (username or password) and cred_url:
                self._notte_client.add_vault_credentials(
                    vid,
                    url=cred_url,
                    username=username,
                    email=username if "@" in username else "",
                    password=password,
                )
                logger.info("Stored credentials in Notte Vault (vaultId=%s) — omitted from LLM prompt", vid)
            return vid
        except Exception as exc:
            logger.warning("Notte Vault sync skipped (%s); using browser-local secret substitution.", type(exc).__name__)
            return self._vault_id

    def _resolve_fill_value(self, raw_value: str) -> str:
        """Resolve `{{VAULT_USERNAME}}` / `{{VAULT_EMAIL}}` / `{{VAULT_PASSWORD}}` at fill time."""
        token = raw_value.strip()
        m = VAULT_TOKEN_RE.fullmatch(token)
        if not m:
            return raw_value
        field_name = m.group(1).lower()

        page_url = self.page.url if self.page else ""
        if self._credential_lookup is not None:
            creds = self._credential_lookup(page_url)
            if not creds:
                raise VaultOriginError(f"No saved login for {_site_host(page_url) or 'this page'}; cannot fill {token}.")
            if field_name == "email":
                return creds.get("email") or creds.get("username") or raw_value
            if field_name == "username":
                return creds.get("username") or creds.get("email") or raw_value
            if field_name not in creds:
                raise VaultOriginError(f"The saved login for {_site_host(page_url)} has no field '{field_name}'.")
            return creds[field_name]

        if token not in ("{{VAULT_USERNAME}}", "{{VAULT_EMAIL}}", "{{VAULT_PASSWORD}}"):
            return raw_value
        if self._credential_url and not same_site(page_url, self._credential_url):
            raise VaultOriginError(
                f"Refusing to fill {token} on {_site_host(page_url) or 'an unknown page'}: "
                f"the saved credentials belong to {_site_host(self._credential_url)}."
            )

        creds = dict(self._credentials)
        if self._vault_id and self.config.is_configured:
            lookup_url = self._credential_url
            if lookup_url:
                try:
                    fetched = self._notte_client.get_vault_credentials(self._vault_id, url=lookup_url)
                    if fetched:
                        creds.update(fetched)
                except Exception:
                    pass

        if token == "{{VAULT_PASSWORD}}":
            return creds.get("password", raw_value)
        if token == "{{VAULT_EMAIL}}":
            return creds.get("email") or creds.get("username") or raw_value
        return creds.get("username") or creds.get("email") or raw_value

    def _providers(self) -> list[BrowserProvider]:
        """Providers to try, in order."""
        local = LocalChromiumProvider()
        if self.backend == "local":
            return [local]
        notte = NotteBrowserProvider(self._notte_client)
        if self.backend == "notte":
            return [notte]
        return [notte, local] if self.config.is_configured else [local]

    def start(self, initial_url: str | None = None) -> BrowserSessionInfo:
        from playwright.sync_api import sync_playwright

        self._playwright_cm = sync_playwright()
        self._playwright = self._playwright_cm.start()

        providers = self._providers()
        for i, provider in enumerate(providers):
            try:
                vault_id = self._provision_vault_credentials(initial_url or "") if provider.name == "notte" else None
                self._browser, self._context, self.page, self.session_info = provider.launch(self._playwright, vault_id=vault_id)
                self._provider = provider
                break
            except Exception as exc:
                if i == len(providers) - 1:
                    self.close()
                    raise
                logger.warning(
                    "%s browser start failed (%s); falling back to %s.", provider.name, type(exc).__name__, providers[i + 1].name
                )

        self.page.set_default_timeout(self.default_timeout_ms)
        if initial_url:
            self.page.goto(initial_url, wait_until="domcontentloaded")
        return self.session_info

    def close(self) -> None:
        try:
            if self._browser is not None:
                self._browser.close()
        except Exception:
            pass
        self._browser = None
        self._context = None
        self.page = None

        try:
            if self._playwright_cm is not None:
                self._playwright_cm.__exit__(None, None, None)
        except Exception:
            pass
        self._playwright_cm = None
        self._playwright = None

        if self._provider is not None and self.session_info is not None:
            self._provider.stop(self.session_info)
            self._provider = None

        if self._owns_notte_client:
            self._notte_client.close()

    def __enter__(self) -> BrowserSession:
        self.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def observe(self, *, full_page: bool = False) -> tuple[dict[str, Any], str | None]:
        if self.page is None:
            raise RuntimeError("Browser session is not started")
        use_v4 = self.observer == "v4" and not full_page
        obs = self.page.evaluate(OBSERVE_JS_V4_VIEWPORT if use_v4 else OBSERVE_JS_V2)
        if full_page and isinstance(obs, dict):
            obs["full_page"] = True
        shot_b64: str | None = None
        if self.vision:
            try:
                raw = self.page.screenshot(type="jpeg", quality=65, full_page=False)
                shot_b64 = base64.b64encode(raw).decode("ascii")
            except Exception as exc:
                logger.warning("Screenshot capture failed (%s)", type(exc).__name__)
        return obs, shot_b64

    @observe_span(name="browser.tool", span_type="tool")
    def execute_tool(self, name: str, args: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
        """Execute one v3 browser tool call and return `(tool_output, optional_screenshot_b64)`."""
        if self.page is None:
            return {"error": "Browser session is not started"}, None

        page = self.page
        span_input: dict[str, Any] = dict(args)
        if name in ("browser_click", "browser_fill", "browser_select") and "ref" in args:
            el_meta = self._last_elements_by_ref.get(str(args["ref"]))
            if el_meta:
                span_input["target_element"] = (
                    f"{el_meta.get('tag', '')} \"{el_meta.get('label', '')}\""
                ).strip()
        elif name == "browser_fill_form":
            annotated_actions = []
            for act in args.get("actions") or []:
                el_meta = self._last_elements_by_ref.get(str(act.get("ref", "")))
                annotated = dict(act)
                if el_meta:
                    annotated["target_label"] = el_meta.get("label", "")
                annotated_actions.append(annotated)
            span_input["actions"] = annotated_actions
            if args.get("submit_ref"):
                sub_meta = self._last_elements_by_ref.get(str(args["submit_ref"]))
                if sub_meta:
                    span_input["submit_label"] = sub_meta.get("label", "")

        update_span(
            name=f"browser.{name}",
            input=span_input,
            metadata={
                "browser.backend": self.session_info.backend if self.session_info else "unknown",
                "notte.session_id": self.session_info.session_id if self.session_info else None,
                "notte.viewer_url": self.session_info.viewer_url if self.session_info else None,
                "notte.vault_id": self.session_info.vault_id if self.session_info else None,
            },
        )

        shot_b64: str | None = None
        out: dict[str, Any]

        if name == "browser_observe":
            obs, shot_b64 = self.observe(full_page=bool(args.get("full_page")))
            out = obs

        elif name == "browser_goto":
            page.goto(str(args["url"]), wait_until="domcontentloaded")
            obs, shot_b64 = self.observe()
            out = {"ok": True, "url": page.url, "observation": obs}

        elif name == "browser_click":
            ref = str(args["ref"])
            loc = page.locator(f'[data-dcb-ref="{ref}"]').first
            if loc.count() == 0:
                out = {"error": f"No element with ref {ref}. Call browser_observe first."}
            elif loc.is_disabled():
                out = {"error": f"Element {ref} is disabled and cannot be clicked."}
            else:
                loc.click(timeout=5000)
                page.wait_for_load_state("domcontentloaded")
                obs, shot_b64 = self.observe()
                out = {"ok": True, "observation": obs}

        elif name == "browser_fill":
            ref = str(args["ref"])
            loc = page.locator(f'[data-dcb-ref="{ref}"]').first
            if loc.count() == 0:
                out = {"error": f"No element with ref {ref}. Call browser_observe first."}
            elif loc.is_disabled():
                out = {"error": f"Input {ref} is disabled and cannot be edited."}
            else:
                loc.fill(self._resolve_fill_value(str(args["value"])), timeout=5000)
                out = {"ok": True}

        elif name == "browser_select":
            ref = str(args["ref"])
            loc = page.locator(f'[data-dcb-ref="{ref}"]').first
            if loc.count() == 0:
                out = {"error": f"No element with ref {ref}."}
            else:
                opt = str(args["option"])
                try:
                    loc.select_option(value=opt, timeout=3000)
                except Exception:
                    loc.select_option(label=opt, timeout=3000)
                out = {"ok": True}

        elif name == "browser_fill_form":
            results_batch: list[dict[str, Any]] = []
            for act in args.get("actions") or []:
                op = act["op"]
                ref = str(act["ref"])
                loc = page.locator(f'[data-dcb-ref="{ref}"]').first
                if loc.count() == 0:
                    results_batch.append({"ref": ref, "error": "not found"})
                    continue
                if loc.is_disabled():
                    results_batch.append({"ref": ref, "error": "disabled"})
                    continue
                if op == "fill":
                    loc.fill(self._resolve_fill_value(str(act.get("value", ""))), timeout=5000)
                elif op == "click":
                    loc.click(timeout=5000)
                elif op == "select":
                    opt = str(act.get("value", ""))
                    try:
                        loc.select_option(value=opt, timeout=3000)
                    except Exception:
                        loc.select_option(label=opt, timeout=3000)
                results_batch.append({"ref": ref, "op": op, "ok": True})

            sub_ref = args.get("submit_ref")
            if sub_ref:
                sloc = page.locator(f'[data-dcb-ref="{sub_ref}"]').first
                if sloc.count() == 0:
                    results_batch.append({"ref": sub_ref, "error": "submit_ref not found"})
                elif sloc.is_disabled():
                    results_batch.append({"ref": sub_ref, "error": "submit_ref disabled"})
                else:
                    sloc.click(timeout=5000)
                    page.wait_for_load_state("domcontentloaded")
                    results_batch.append({"ref": sub_ref, "op": "submit_click", "ok": True})

            obs, shot_b64 = self.observe()
            out = {"ok": True, "actions": results_batch, "observation": obs}

        elif name == "browser_wait":
            secs = max(1, min(15, int(args.get("seconds", 3))))
            page.wait_for_timeout(secs * 1000)
            obs, shot_b64 = self.observe()
            out = {"ok": True, "waited_seconds": secs, "observation": obs}

        elif name == "browser_scroll":
            tgt = str(args.get("target", "page"))
            pos = str(args.get("position", "bottom"))
            scroll_res = page.evaluate(
                """([tgt, pos]) => {
                    const el = tgt === 'page'
                        ? document.scrollingElement
                        : document.querySelector(`[data-dcb-ref="${tgt}"]`);
                    if (!el) return { error: 'Scrollable target not found: ' + tgt };
                    if (pos === 'bottom') el.scrollTop = el.scrollHeight;
                    else if (pos === 'top') el.scrollTop = 0;
                    else if (pos === 'down') el.scrollTop += Math.max(300, el.clientHeight * 0.8);
                    else if (pos === 'up') el.scrollTop -= Math.max(300, el.clientHeight * 0.8);
                    el.dispatchEvent(new Event('scroll', { bubbles: true }));
                    return { ok: true, scrollTop: Math.round(el.scrollTop), scrollHeight: Math.round(el.scrollHeight) };
                }""",
                [tgt, pos],
            )
            page.wait_for_timeout(150)
            obs, shot_b64 = self.observe()
            out = {**scroll_res, "observation": obs}

        else:
            out = {"error": f"Unknown browser tool: {name}"}

        obs_payload: dict[str, Any] | None = None
        if isinstance(out, dict):
            if isinstance(out.get("observation"), dict):
                obs_payload = out["observation"]
            elif "elements" in out and "text" in out:
                obs_payload = out

        span_output: dict[str, Any] = {
            "url": (obs_payload or {}).get("url") or (page.url if self.page else None),
            "title": (obs_payload or {}).get("title"),
            "ok": out.get("ok", "error" not in out) if isinstance(out, dict) else True,
            "error": out.get("error") if isinstance(out, dict) else None,
            "screenshot_sent_to_agent": bool(shot_b64),
        }
        if obs_payload is not None:
            raw_elements = obs_payload.get("elements") or []
            self._last_elements_by_ref = {
                str(e["ref"]): e for e in raw_elements if isinstance(e, dict) and e.get("ref")
            }
            compact_elements: list[str] = []
            for e in raw_elements[:45]:
                if not isinstance(e, dict):
                    continue
                tag = e.get("tag", "")
                etype = f":{e['type']}" if e.get("type") else ""
                flags = []
                if e.get("disabled"):
                    flags.append("disabled")
                if e.get("checked") is True:
                    flags.append("checked")
                if e.get("expanded") is not None:
                    flags.append("expanded" if e["expanded"] else "collapsed")
                flag_str = f" ({', '.join(flags)})" if flags else ""
                compact_elements.append(f"{e.get('ref')} [{tag}{etype}] {e.get('label', '')}{flag_str}".strip())

            span_output["elements_count"] = len(raw_elements)
            span_output["page_text"] = str(obs_payload.get("text") or "")[:3500]
            span_output["elements"] = compact_elements
            if obs_payload.get("scrollable"):
                span_output["scrollable"] = obs_payload["scrollable"]

        update_span(output=span_output)
        return out, shot_b64
