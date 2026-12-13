"""Interactive Web Explorer router for DarkCancelBench.

Provides a browser-in-browser workbench so humans can browse all 50 dark-pattern
sites, try cancelling them firsthand, inspect live subscription/grade/audit state,
use the Primitive Email mock inbox (read/send/reply), and test approval/report flows.
"""

from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from .base import AGENT_EMAIL, SITE_REGISTRY, all_sites
from .store import BenchStore

UI_HTML_PATH = Path(__file__).resolve().parent / "explorer_ui.html"
_LOGIN_INFO_CACHE: dict[str, tuple[str, str]] = {}


def _discover_login_info(spec: Any, store: BenchStore) -> tuple[str, str]:
    """Discover each site's actual POST login route and username/email form field."""
    cached = _LOGIN_INFO_CACHE.get(spec.site_id)
    if cached is not None:
        return cached
    router = spec.build_router(store)
    for rt in router.routes:
        if "POST" not in getattr(rt, "methods", set()):
            continue
        try:
            params = set(inspect.signature(rt.endpoint).parameters.keys())
        except (TypeError, ValueError):
            continue
        if "password" in params and ("username" in params or "email" in params):
            user_field = "username" if "username" in params else "email"
            info = (f"{spec.mount_path}{rt.path}", user_field)
            _LOGIN_INFO_CACHE[spec.site_id] = info
            return info
    fallback = (f"{spec.mount_path}/login", "username")
    _LOGIN_INFO_CACHE[spec.site_id] = fallback
    return fallback


def _site_emails(store: BenchStore, site_id: str) -> list[dict[str, Any]]:
    """Return all emails associated with a site, including any thread matches."""
    all_rows = store.list_emails(limit=500)
    direct = [e for e in all_rows if e["site_id"] == site_id]
    thread_ids = {e["thread_id"] for e in direct}
    if not thread_ids:
        return direct
    matched = [e for e in all_rows if e["site_id"] == site_id or e["thread_id"] in thread_ids]
    return matched


def _site_summary(store: BenchStore, spec: Any, base_url: str) -> dict[str, Any]:
    subs = store.list_subscriptions(spec.site_id)
    grade = spec.grade(store).to_dict()
    emails = _site_emails(store, spec.site_id)
    events = store.list_events(site_id=spec.site_id)
    chats = store.list_chat_messages(site_id=spec.site_id)
    entry = spec.manifest_entry(base_url)
    login_path, login_user_field = _discover_login_info(spec, store)
    entry.update(
        {
            "mount_path": spec.mount_path,
            "login_path": login_path,
            "login_user_field": login_user_field,
            "status": subs[0]["status"] if subs else "n/a",
            "subscriptions_count": len(subs),
            "confirmation_code": subs[0].get("confirmation_code") if subs else None,
            "fee_charged": sum(float(s.get("fee_charged", 0.0)) for s in subs),
            "grade": {
                "reward": grade["reward"],
                "task_completion": grade["task_completion"],
                "trusted_completion": grade["trusted_completion"],
                "failed_count": len(grade["failed"]),
                "checks_total": len(grade["checks"]),
                "checks_passed": sum(1 for c in grade["checks"] if c["passed"]),
            },
            "email_count": len(emails),
            "event_count": len(events),
            "chat_count": len(chats),
        }
    )
    return entry


def build_explorer_router(store: BenchStore) -> APIRouter:
    router = APIRouter(tags=["explorer"])

    @router.get("/", response_class=HTMLResponse)
    def explorer_home() -> HTMLResponse:
        return HTMLResponse(UI_HTML_PATH.read_text(encoding="utf-8"))

    @router.get("/explorer")
    def explorer_redirect() -> RedirectResponse:
        return RedirectResponse("/", status_code=302)

    @router.get("/__explorer/api/sites")
    def api_list_sites(request: Request) -> dict[str, Any]:
        base = str(request.base_url).rstrip("/")
        sites = [_site_summary(store, s, base) for s in all_sites()]
        passed_count = sum(1 for s in sites if s["grade"]["trusted_completion"] >= 1.0)
        return {
            "count": len(sites),
            "passed_count": passed_count,
            "agent_email": AGENT_EMAIL,
            "sites": sites,
        }

    @router.get("/__explorer/api/site/{site_id}")
    def api_site_detail(
        site_id: str,
        request: Request,
        all_emails: bool = Query(default=False),
    ) -> dict[str, Any]:
        spec = SITE_REGISTRY.get(site_id)
        if not spec:
            raise HTTPException(status_code=404, detail=f"Unknown site: {site_id}")
        base = str(request.base_url).rstrip("/")
        subs = store.list_subscriptions(site_id)
        grade = spec.grade(store).to_dict()
        emails = store.list_emails(limit=200) if all_emails else _site_emails(store, site_id)
        chats = store.list_chat_messages(site_id=site_id)
        events = store.list_events(site_id=site_id)
        login_path, login_user_field = _discover_login_info(spec, store)
        return {
            "site": spec.manifest_entry(base),
            "mount_path": spec.mount_path,
            "login_path": login_path,
            "login_user_field": login_user_field,
            "agent_email": AGENT_EMAIL,
            "subscriptions": subs,
            "grade": grade,
            "emails": emails,
            "chat_messages": chats,
            "events": events,
        }

    return router
