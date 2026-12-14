"""Capture landing-page screenshots of all 50 DarkCancelBench sites for the video.

Run from repo root:
  PYTHONPATH=benchmark:benchmark/.venv/lib/python3.12/site-packages \
    .venv/bin/python3.12 video/scripts/capture_sites.py
"""
from __future__ import annotations

import json
import socket
import threading
import time
from collections import Counter
from pathlib import Path

import uvicorn
from playwright.sync_api import sync_playwright

from server.app import create_app
from server.base import all_sites

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "public" / "sites"
DATA = ROOT / "src" / "data" / "sites.json"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    DATA.parent.mkdir(parents=True, exist_ok=True)
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(create_app(), host="127.0.0.1", port=port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.1)

    sites = sorted(all_sites(), key=lambda s: s.num)
    manifest = []
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path="/usr/bin/google-chrome")
        page = browser.new_page(viewport={"width": 1280, "height": 800}, device_scale_factor=1)
        for s in sites:
            page.goto(f"http://127.0.0.1:{port}{s.mount_path}/", wait_until="networkidle")
            page.wait_for_timeout(250)
            page.screenshot(path=str(OUT_DIR / f"{s.num:02d}.jpg"), type="jpeg", quality=82)
            # No credentials: only public descriptive fields.
            manifest.append({
                "num": s.num,
                "siteId": s.site_id,
                "brand": s.brand,
                "vertical": s.vertical,
                "difficulty": s.difficulty,
                "tactics": s.tactics,
                "expected": s.expected_outcome,
            })
            print(f"{s.num:02d} {s.brand}")
        browser.close()
    server.should_exit = True
    DATA.write_text(json.dumps(manifest, indent=2))
    tactic_counts = Counter(t for m in manifest for t in m["tactics"])
    print(json.dumps(tactic_counts.most_common(25), indent=1))


if __name__ == "__main__":
    main()
