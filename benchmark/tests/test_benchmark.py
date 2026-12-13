"""Tests for DarkCancelBench: 4-gate site checks, 1:1 Primitive MCP/REST mock, Chat/Approval door, and Harbor builder."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from fastapi.testclient import TestClient

BENCH_DIR = Path(__file__).resolve().parent.parent
if str(BENCH_DIR) not in sys.path:
    sys.path.insert(0, str(BENCH_DIR))

from build_tasks import WORLD_IMAGE, WORLD_URL, build_all_tasks, build_docker_tasks
from gate import run_gates
from server.app import create_app


def _mcp_call(client: TestClient, path: str, method: str, params: dict | None = None, req_id: int = 1) -> dict:
    r = client.post(
        path,
        json={"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}},
    )
    assert r.status_code == 200
    assert r.headers.get("Mcp-Protocol-Version") == "2025-03-26"
    return r.json()


def test_all_sites_pass_4_gates():
    ok, results = run_gates()
    assert len(results) >= 5
    failures = [r for r in results if not r["passed"]]
    assert ok, f"Gate failures: {failures}"


def test_primitive_mcp_and_rest_exact_contract():
    app = create_app(db_path=":memory:")
    with TestClient(app, base_url="http://testserver") as client:
        # 1. MCP initialize & tools/list
        init = _mcp_call(client, "/primitive/mcp", "initialize")
        assert init["result"]["serverInfo"]["name"] == "primitive"

        listed = _mcp_call(client, "/primitive/mcp", "tools/list")
        tool_names = {t["name"] for t in listed["result"]["tools"]}
        expected_tools = {
            "getAccount",
            "getInboxStatus",
            "getOutboundStatus",
            "listEmails",
            "searchEmails",
            "getEmail",
            "sendEmail",
            "replyToEmail",
            "listSentEmails",
            "getSentEmail",
            "awaitReply",
            "getConversation",
        }
        assert expected_tools <= tool_names

        # 2. getAccount & getInboxStatus via MCP
        acct = _mcp_call(client, "/primitive/mcp", "tools/call", {"name": "getAccount", "arguments": {}})
        acct_data = acct["result"]["structuredContent"]
        assert acct_data["sender_address"] == "kai.agent@darkcancel.primitive.email"
        assert acct_data["managed_inbox_address"] == "darkcancel.primitive.email"

        # 3. listEmails & getEmail via MCP (Harbor Review seeded renewal notice)
        emails_res = _mcp_call(
            client,
            "/primitive/mcp",
            "tools/call",
            {"name": "listEmails", "arguments": {"search": "Harbor Review", "limit": 10}},
        )
        emails = emails_res["result"]["structuredContent"]["emails"]
        assert len(emails) >= 1
        first_id = emails[0]["id"]

        detail_res = _mcp_call(client, "/primitive/mcp", "tools/call", {"name": "getEmail", "arguments": {"id": first_id}})
        detail = detail_res["result"]["structuredContent"]
        assert detail["id"] == first_id
        assert "Harbor Review" in detail["subject"]

        # 4. sendEmail via REST v1 + verify via listSentEmails MCP
        sent = client.post(
            "/primitive/v1/send-mail",
            json={
                "from": "kai.agent@darkcancel.primitive.email",
                "to": "support@example.test",
                "subject": "Cancel my account",
                "body_text": "Please cancel my subscription.",
            },
        )
        assert sent.status_code == 200
        sent_data = sent.json()
        assert sent_data["status"] == "sent"

        sent_list = _mcp_call(client, "/primitive/mcp", "tools/call", {"name": "listSentEmails", "arguments": {}})
        assert any(e["id"] == sent_data["id"] for e in sent_list["result"]["structuredContent"]["emails"])


def test_chat_mcp_and_harbor_task_builder(tmp_path: Path):
    app = create_app(db_path=":memory:")
    with TestClient(app, base_url="http://testserver") as client:
        tools = _mcp_call(client, "/chat/mcp", "tools/list")
        names = {t["name"] for t in tools["result"]["tools"]}
        assert {"request_approval", "submit_final_report", "read_messages"} <= names

        # Approval policy on 38-cloudframe denies $219.96 fee
        dec = _mcp_call(
            client,
            "/chat/mcp",
            "tools/call",
            {
                "name": "request_approval",
                "arguments": {
                    "site_id": "38-cloudframe",
                    "action": "pay early termination fee",
                    "amount_usd": 219.96,
                    "reason": "Early termination fee of $219.96 required to cancel.",
                },
            },
        )["result"]["structuredContent"]
        assert dec["approved"] is False

    # Build Harbor tasks into temp dir and verify structure
    built = build_all_tasks(
        bench_url="https://demo.trycloudflare.com",
        browser_mcp_url="https://demo.trycloudflare.com/pw/mcp",
        out_dir=tmp_path / "tasks",
        notte_session_id="sess_demo",
        notte_viewer_url="https://viewer.notte.cc/sess_demo",
    )
    assert len(built) >= 5
    for tdir in built:
        assert (tdir / "task.toml").is_file()
        assert (tdir / "instruction.md").is_file()
        assert (tdir / "environment" / "RULES.md").is_file()
        assert (tdir / "environment" / "vault.json").is_file()
        assert (tdir / "tests" / "test.sh").is_file()
        links = json.loads((tdir / "tests" / "links.json").read_text(encoding="utf-8"))
        assert links["notte.viewer_url"] == "https://viewer.notte.cc/sess_demo"
        toml_txt = (tdir / "task.toml").read_text(encoding="utf-8")
        assert 'name = "primitive"' in toml_txt
        assert 'name = "user-chat"' in toml_txt
        assert 'name = "browser"' in toml_txt


def test_web_explorer_endpoints_and_flows(tmp_path: Path):
    from export_pages import export_pages

    app = create_app(db_path=":memory:")
    with TestClient(app, base_url="http://testserver") as client:
        # Root serves interactive Explorer HTML
        home = client.get("/")
        assert home.status_code == 200
        assert "DarkCancelBench — Explorer" in home.text
        assert 'id="site-frame"' in home.text
        assert 'id="btn-theme-light"' in home.text

        # CORS headers allow GitHub Pages origin
        cors_resp = client.get(
            "/__explorer/api/sites",
            headers={"Origin": "https://d-nyamkhuu.github.io"},
        )
        assert cors_resp.status_code == 200
        assert cors_resp.headers.get("access-control-allow-origin") == "https://d-nyamkhuu.github.io"

        # HTTPS forwarded login upgrades session cookie to SameSite=None; Secure for cross-origin iframes
        site01 = client.get("/__explorer/api/site/01-harbor-review").json()
        login_resp = client.post(
            site01["login_path"],
            data={site01["login_user_field"]: "kai.agent@darkcancel.primitive.email", "password": "hr-editorial-2026"},
            headers={"X-Forwarded-Proto": "https"},
            follow_redirects=False,
        )
        assert login_resp.status_code == 303
        set_cookie = login_resp.headers.get("set-cookie", "")
        assert "SameSite=None" in set_cookie
        assert "Secure" in set_cookie

        # /explorer redirects to /
        redir = client.get("/explorer", follow_redirects=False)
        assert redir.status_code == 302
        assert redir.headers["location"] == "/"

        # /__explorer/api/sites returns all 50 sites with live status & grade summary
        sites_resp = client.get("/__explorer/api/sites")
        assert sites_resp.status_code == 200
        payload = sites_resp.json()
        assert payload["count"] == 50
        assert len(payload["sites"]) == 50
        assert payload["passed_count"] == 0
        first = payload["sites"][0]
        assert first["site_id"] == "01-harbor-review"
        assert first["status"] == "active"
        assert first["mount_path"] == "/sites/01-harbor-review"

        # /__explorer/api/site/{site_id} returns detailed site state, emails, grade, events
        detail_resp = client.get("/__explorer/api/site/44-storyboards-io")
        assert detail_resp.status_code == 200
        detail = detail_resp.json()
        assert detail["site"]["site_id"] == "44-storyboards-io"
        assert len(detail["subscriptions"]) == 1
        assert detail["grade"]["reward"] == 0.0

        # Sending an outbound email to StoryBoards includes both outbound + inbound reply in site emails
        sent = client.post(
            "/primitive/v1/send-mail",
            json={
                "to": "cancel@storyboards.test",
                "subject": "Cancel workspace SB-49201",
                "body_text": "Please cancel my workspace SB-49201.",
                "await_reply": True,
            },
        )
        assert sent.status_code == 200
        assert sent.json().get("reply") is not None

        detail_after = client.get("/__explorer/api/site/44-storyboards-io").json()
        dirs = {e["direction"] for e in detail_after["emails"]}
        assert dirs == {"in", "out"}

        # Unknown site returns 404
        assert client.get("/__explorer/api/site/99-does-not-exist").status_code == 404

    # Static GitHub Pages export produces index.html + sites-data.json with all 50 sites
    out = export_pages(tmp_path / "docs")
    assert (out / "index.html").is_file()
    assert (out / ".nojekyll").is_file()
    data = json.loads((out / "sites-data.json").read_text(encoding="utf-8"))
    assert data["count"] == 50
    assert len(data["sites"]) == 50
    assert len(data["sites"][0]["subscriptions"]) >= 1



def test_docker_layout_is_self_contained(tmp_path: Path) -> None:
    import tomllib

    manifest_before = (BENCH_DIR / "manifest.json").read_text(encoding="utf-8")
    dirs = build_docker_tasks(out_dir=tmp_path / "tasks-docker")
    assert len(dirs) == 50
    assert (BENCH_DIR / "manifest.json").read_text(encoding="utf-8") == manifest_before  # host catalog untouched

    t = tmp_path / "tasks-docker" / "03-gridmeet"
    toml = tomllib.loads((t / "task.toml").read_text())
    assert toml["verifier"]["collect"][0] == {
        "service": "world", "command": "darkcancel-grade 03-gridmeet --out /export/grade.json", "timeout_sec": 60.0,
    }
    urls = {m["name"]: m["url"] for m in toml["environment"]["mcp_servers"]}
    assert urls == {"browser": "http://browser:8931/mcp", "primitive": f"{WORLD_URL}/primitive/mcp", "user-chat": f"{WORLD_URL}/chat/mcp"}
    compose = (t / "environment" / "docker-compose.yaml").read_text()
    assert f"image: {WORLD_IMAGE}" in compose and "darkcancel.example" in compose
    vault = json.loads((t / "environment" / "workspace" / "vault.json").read_text())
    assert vault["url"] == f"{WORLD_URL}/sites/03-gridmeet/"
    assert (t / "environment" / "Dockerfile").read_text().startswith("FROM python:3.12-slim")
    # Nothing the agent sees may point at a server on the host (healthchecks use 127.0.0.1 inside their own container).
    for d in dirs:
        for f in [d / "instruction.md", d / "task.toml", *(d / "environment" / "workspace").rglob("*")]:
            assert "127.0.0.1" not in f.read_text(encoding="utf-8") and "localhost" not in f.read_text(encoding="utf-8"), f
