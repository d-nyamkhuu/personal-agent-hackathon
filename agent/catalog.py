"""Minimal site catalog loader for Codex instructions and Notte Vault credential lookup."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from .config import REPO_ROOT, AgentConfig

BENCH_MANIFEST = REPO_ROOT / "benchmark" / "manifest.json"
BENCH_TASKS_DIR = REPO_ROOT / "benchmark" / "tasks"


@dataclass(frozen=True)
class SiteEntry:
    site_id: str
    brand: str
    url: str
    credentials: dict[str, str] = field(default_factory=dict)


def load_catalog(config: AgentConfig) -> list[SiteEntry]:
    """Load known sites from an optional `AGENT_VAULT_FILE` and DarkCancelBench manifest."""
    entries: list[SiteEntry] = []

    if config.vault_file and config.vault_file.is_file():
        try:
            raw = json.loads(config.vault_file.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and raw.get("site_id"):
                raw = [raw]  # DarkCancelBench task shape: one site per vault.json
            items = raw if isinstance(raw, list) else (raw.get("sites") if isinstance(raw, dict) else [])
            if isinstance(items, dict):
                # personal-agent-bench shape: {"sites": {"coastbank": {"url": ..., "username": ..., "password": ...}}}
                items = [
                    {
                        "site_id": name,
                        "brand": name,
                        "url": str(v.get("url") or ""),
                        "credentials": {k: str(val) for k, val in v.items() if k != "url" and isinstance(val, (str, int, float))},
                    }
                    for name, v in items.items()
                    if isinstance(v, dict)
                ]
            for item in items or []:
                if isinstance(item, dict) and item.get("site_id") and item.get("url"):
                    entries.append(
                        SiteEntry(
                            site_id=str(item["site_id"]),
                            brand=str(item.get("brand") or item["site_id"]),
                            url=str(item["url"]),
                            credentials=dict(item.get("credentials") or {}),
                        )
                    )
        except (OSError, json.JSONDecodeError):
            pass

    if BENCH_MANIFEST.is_file() and config.mode != "pab":
        try:
            manifest = json.loads(BENCH_MANIFEST.read_text(encoding="utf-8"))
            base_url = config.bench_url or str(manifest.get("bench_url") or "http://127.0.0.1:8788")
            for site in manifest.get("sites") or []:
                site_id = str(site.get("site_id") or "")
                if not site_id:
                    continue
                creds: dict[str, str] = {}
                vault_path = BENCH_TASKS_DIR / site_id / "environment" / "vault.json"
                if vault_path.is_file():
                    try:
                        creds = dict(json.loads(vault_path.read_text(encoding="utf-8")).get("credentials") or {})
                    except (OSError, json.JSONDecodeError):
                        pass
                mount_path = str(site.get("mount_path") or f"/sites/{site_id}")
                entries.append(
                    SiteEntry(
                        site_id=site_id,
                        brand=str(site.get("brand") or site_id),
                        url=f"{base_url.rstrip('/')}{mount_path}/",
                        credentials=creds,
                    )
                )
        except (OSError, json.JSONDecodeError):
            pass

    return entries


def lookup_site(config: AgentConfig, *, site_id: str = "", url: str = "") -> SiteEntry | None:
    """Find a catalog entry by exact `site_id` or URL prefix (used to load Notte Vault credentials)."""
    sid = site_id.strip().lower()
    u = url.strip().lower().rstrip("/")
    for entry in load_catalog(config):
        e_sid = entry.site_id.lower()
        e_url = entry.url.lower().rstrip("/")
        if sid and e_sid == sid:
            return entry
        if u and e_url and (u == e_url or u.startswith(e_url + "/") or f"/sites/{e_sid}" in u):
            return entry
    return None


def write_sites_index(config: AgentConfig, dest: Path) -> Path:
    """Write a compact `Brand | site_id | url` file for Codex to search via grep (never includes passwords)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"{e.brand} | {e.site_id} | {e.url}" for e in load_catalog(config)]
    dest.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return dest


def credentials_for_url(config: AgentConfig, url: str) -> dict[str, str] | None:
    """Saved credentials for the site that `url` belongs to (host match), or None."""
    from .browser import same_site  # local import: browser imports config only

    for e in load_catalog(config):
        if e.credentials and e.url and same_site(url, e.url):
            return dict(e.credentials)
    return None


def vault_summary(config: AgentConfig) -> list[dict[str, object]]:
    """What the model may know about the vault: site, URL, which fields exist (never the values)."""
    return [
        {"site": e.site_id, "url": e.url, "fields": sorted(e.credentials)}
        for e in load_catalog(config)
        if e.credentials and e.url
    ]


def find_sites(config: AgentConfig, query: str = "", *, limit: int = 15) -> list[dict[str, str]]:
    """Search catalog entries by brand / site_id substring (never returns credentials)."""
    q = query.strip().lower()
    out: list[dict[str, str]] = []
    for e in load_catalog(config):
        hay = f"{e.brand} {e.site_id}".lower()
        if not q or q in hay or any(tok and tok in hay for tok in q.split()):
            out.append({"brand": e.brand, "site_id": e.site_id, "url": e.url})
        if len(out) >= limit:
            break
    return out
