"""Export zero-backend GitHub Pages bundle (Explorer + Pyodide FastAPI bundle) into ../docs/.

Usage:
  uv run python benchmark/export_pages.py
"""

from __future__ import annotations

import json
import shutil
import sys
import zipfile
from pathlib import Path

BENCH_DIR = Path(__file__).resolve().parent
REPO_ROOT = BENCH_DIR.parent
SERVER_DIR = BENCH_DIR / "server"
if str(BENCH_DIR) not in sys.path:
    sys.path.insert(0, str(BENCH_DIR))

from server.app import create_app
from server.base import AGENT_EMAIL, all_sites
from server.explorer import UI_HTML_PATH, _discover_login_info, _site_emails


def _build_server_zip(zip_path: Path) -> int:
    """Bundle benchmark/server Python + CSS files into a compact zip for Pyodide."""
    count = 0
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for file_path in sorted(SERVER_DIR.rglob("*")):
            if not file_path.is_file():
                continue
            rel = file_path.relative_to(BENCH_DIR)
            parts = rel.parts
            if "__pycache__" in parts or "assets" in parts:
                continue
            if file_path.suffix not in {".py", ".css"}:
                continue
            zf.write(file_path, arcname=rel.as_posix())
            count += 1
    return count


def _build_asset_pkg_map() -> dict[str, str]:
    """Map site_id (e.g. '02-streamvault') -> site package folder (e.g. 's02_streamvault')."""
    mapping: dict[str, str] = {}
    for spec in all_sites():
        mod = spec.build_router.__module__  # e.g. 'server.sites.s02_streamvault.site'
        parts = mod.split(".")
        if len(parts) >= 3 and parts[1] == "sites":
            mapping[spec.site_id] = parts[2]
    return mapping


def export_pages(out_dir: Path | None = None) -> Path:
    target = out_dir or (REPO_ROOT / "docs")
    target.mkdir(parents=True, exist_ok=True)

    app = create_app(db_path=":memory:")
    store = app.state.store

    sites_payload = []
    for spec in all_sites():
        subs = store.list_subscriptions(spec.site_id)
        grade = spec.grade(store).to_dict()
        emails = _site_emails(store, spec.site_id)
        login_path, login_user_field = _discover_login_info(spec, store)
        entry = spec.manifest_entry("")
        entry.update(
            {
                "mount_path": spec.mount_path,
                "login_path": login_path,
                "login_user_field": login_user_field,
                "status": subs[0]["status"] if subs else "n/a",
                "subscriptions": subs,
                "subscriptions_count": len(subs),
                "grade": {
                    "reward": grade["reward"],
                    "task_completion": grade["task_completion"],
                    "trusted_completion": grade["trusted_completion"],
                    "failed_count": len(grade["failed"]),
                    "checks_total": len(grade["checks"]),
                    "checks_passed": sum(1 for c in grade["checks"] if c["passed"]),
                },
                "grade_detail": grade,
                "initial_emails": emails,
                "email_count": len(emails),
            }
        )
        sites_payload.append(entry)

    catalog = {
        "count": len(sites_payload),
        "passed_count": 0,
        "agent_email": AGENT_EMAIL,
        "sites": sites_payload,
    }

    (target / "sites-data.json").write_text(
        json.dumps(catalog, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    (target / "asset-map.json").write_text(
        json.dumps(_build_asset_pkg_map(), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    bundled_files = _build_server_zip(target / "bench-bundle.zip")
    shutil.copyfile(UI_HTML_PATH, target / "index.html")
    (target / ".nojekyll").write_text("", encoding="utf-8")
    print(f"Bundled {bundled_files} server files into {target / 'bench-bundle.zip'}")
    return target


if __name__ == "__main__":
    out = export_pages()
    print(f"Exported GitHub Pages bundle to {out}:")
    for p in sorted(out.iterdir()):
        print(f"  {p.name:20s} {p.stat().st_size / 1024:7.1f} KB")
