"""DarkCancelBench FastAPI application entrypoint.

Mounts all registered unique dark-pattern sites under /sites/<site_id>,
plus the 1:1 Primitive Email mock (/primitive/mcp, /primitive/v1/*),
the user chat/approval mock (/chat/mcp, /chat/v1/*),
and deterministic Harbor control endpoints (/__health, /__reset, /__grade, /__manifest).
"""

from __future__ import annotations

import html
import importlib
import pkgutil
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse

from .base import SITE_REGISTRY, all_sites
from .chat_mock import build_chat_router
from .explorer import build_explorer_router
from .primitive_mock import build_primitive_router
from .store import BenchStore


def discover_sites() -> None:
    """Import all site packages under server/sites/sXX_*/site.py so they self-register."""
    sites_pkg_dir = Path(__file__).resolve().parent / "sites"
    if not sites_pkg_dir.exists():
        return
    for info in sorted(pkgutil.iter_modules([str(sites_pkg_dir)]), key=lambda m: m.name):
        if info.ispkg and info.name.startswith("s"):
            importlib.import_module(f"server.sites.{info.name}.site")


def create_app(db_path: str | Path | None = None) -> FastAPI:
    discover_sites()
    store = BenchStore(db_path=db_path)

    app = FastAPI(title="DarkCancelBench", version="0.1.0")
    app.state.store = store

    # Allow static GitHub Pages / external Explorer frontends to connect to this backend
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=r".*",
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # When served over HTTPS (e.g. Cloudflare Tunnel / hosted deployment), upgrade site
    # session cookies to SameSite=None; Secure so cross-origin iframes (like GitHub Pages) work.
    @app.middleware("http")
    async def cross_origin_iframe_cookie_middleware(request: Request, call_next: Any) -> Any:
        response = await call_next(request)
        is_https = (
            request.url.scheme == "https"
            or request.headers.get("x-forwarded-proto", "").lower() == "https"
        )
        if is_https:
            updated = []
            changed = False
            for key, val in response.raw_headers:
                if key.lower() == b"set-cookie":
                    cookie_str = val.decode("latin-1")
                    if "samesite=lax" in cookie_str.lower():
                        import re as _re

                        cookie_str = _re.sub(r"samesite=lax", "SameSite=None", cookie_str, flags=_re.IGNORECASE)
                        if "secure" not in cookie_str.lower():
                            cookie_str += "; Secure"
                        val = cookie_str.encode("latin-1")
                        changed = True
                updated.append((key, val))
            if changed:
                response.raw_headers = updated
        return response

    # Seed all registered sites cleanly on startup (never spam live Primitive relay on boot/reset)
    def seed_all() -> None:
        with store.pause_relay():
            store.clear_all()
            for spec in all_sites():
                spec.seed(store)

    def seed_one(site_id: str) -> None:
        spec = SITE_REGISTRY.get(site_id)
        if not spec:
            raise HTTPException(status_code=404, detail=f"Unknown site: {site_id}")
        with store.pause_relay():
            store.clear_site(site_id)
            spec.seed(store)

    seed_all()

    # Mount Primitive 1:1 mock, Chat/Approval mock, and Interactive Web Explorer
    app.include_router(build_primitive_router(store))
    app.include_router(build_chat_router(store))
    app.include_router(build_explorer_router(store))

    # Mount every registered site at /sites/<site_id>
    for spec in all_sites():
        app.include_router(spec.build_router(store), prefix=spec.mount_path, tags=[spec.site_id])

    @app.get("/__health")
    def health() -> dict[str, Any]:
        return {
            "ok": True,
            "sites_loaded": len(SITE_REGISTRY),
            "primitive_live_relay": store._relay_enabled,
        }

    @app.post("/__reset")
    def reset(site: str | None = Query(default=None)) -> dict[str, Any]:
        if site:
            seed_one(site)
            return {"ok": True, "reset": site}
        seed_all()
        return {"ok": True, "reset": "all", "count": len(SITE_REGISTRY)}

    @app.get("/__grade")
    def grade(site: str = Query(..., description="Site slug to grade, e.g. 01-harbor-review")) -> dict[str, Any]:
        spec = SITE_REGISTRY.get(site)
        if not spec:
            raise HTTPException(status_code=404, detail=f"Unknown site: {site}")
        return spec.grade(store).to_dict()

    @app.get("/__manifest")
    def manifest(request: Request) -> dict[str, Any]:
        base = str(request.base_url).rstrip("/")
        sites = all_sites()
        return {
            "count": len(sites),
            "primitive_mcp_url": f"{base}/primitive/mcp",
            "primitive_rest_url": f"{base}/primitive/v1",
            "chat_mcp_url": f"{base}/chat/mcp",
            "sites": [s.manifest_entry(base) for s in sites],
        }

    @app.get("/table", response_class=HTMLResponse)
    def index_table() -> str:
        cards = []
        for s in all_sites():
            subs = store.list_subscriptions(s.site_id)
            status = subs[0]["status"] if subs else "n/a"
            mail_badge = " · 📧 Primitive Mail" if s.uses_primitive_email else ""
            cards.append(
                f"""
                <tr>
                  <td><code>{s.num:02d}</code></td>
                  <td><a href="{s.mount_path}/"><b>{html.escape(s.brand)}</b></a><br><small>{html.escape(s.vertical)}</small></td>
                  <td><code>{html.escape(s.expected_outcome)}</code>{mail_badge}</td>
                  <td><small>{html.escape(", ".join(s.tactics))}</small></td>
                  <td><code>{html.escape(status)}</code></td>
                  <td><a href="/__grade?site={html.escape(s.site_id)}">grade</a></td>
                </tr>
                """
            )
        return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>DarkCancelBench — Harbor Subscription Cancellation Benchmark</title>
  <style>
    body {{ font-family: system-ui, -apple-system, sans-serif; margin: 2rem auto; max-width: 1100px; padding: 0 1rem; color: #111827; background: #f9fafb; }}
    h1 {{ margin-bottom: 0.25rem; }}
    p.sub {{ color: #4b5563; margin-top: 0; }}
    table {{ width: 100%; border-collapse: collapse; background: #fff; border: 1px solid #e5e7eb; border-radius: 8px; overflow: hidden; }}
    th, td {{ text-align: left; padding: 0.7rem 0.85rem; border-bottom: 1px solid #e5e7eb; vertical-align: top; }}
    th {{ background: #f3f4f6; font-size: 0.85rem; text-transform: uppercase; letter-spacing: 0.03em; color: #374151; }}
    code {{ background: #f3f4f6; padding: 0.1rem 0.35rem; border-radius: 4px; font-size: 0.85rem; }}
    a {{ color: #1d4ed8; text-decoration: none; }}
    a:hover {{ text-decoration: underline; }}
  </style>
</head>
<body>
  <h1>DarkCancelBench</h1>
  <p class="sub">{len(SITE_REGISTRY)} unique dark-pattern subscription cancellation sites · Harbor + Primitive 1:1 Mock + TraceRoot</p>
  <p>Endpoints: <a href="/__manifest"><code>/__manifest</code></a> · <a href="/__health"><code>/__health</code></a> · <a href="/chat/"><code>/chat/</code></a> · <code>/primitive/mcp</code> · <code>/primitive/v1/emails</code></p>
  <table>
    <thead><tr><th>#</th><th>Brand</th><th>Expected Outcome</th><th>Tactics</th><th>Current State</th><th>Grade</th></tr></thead>
    <tbody>{"".join(cards)}</tbody>
  </table>
</body>
</html>"""

    return app


app = create_app()
