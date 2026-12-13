"""Tests for personal-agent-bench mode: vault catalog, per-host creds, R1 gate threshold, BayChat approvals."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent.bench import BayChatChannel, StreamableMcpClient, format_approval_message
from agent.browser import BrowserSession, VaultOriginError
from agent.catalog import credentials_for_url, load_catalog, vault_summary
from agent.config import AgentConfig, BrowserConfig, LLMConfig, NotteConfig, PhotonConfig, PrimitiveConfig, TracingConfig
from agent.playbook import build_bench_instructions
from agent.tools import CancelGuardToolsServer, TurnContext
from agent.trust import AgentStateStore

VAULT = {
    "owner": "Kai",
    "sites": {
        "coastbank": {"url": "http://coastbank.example", "username": "kailindqvist", "password": "Fog!bank"},
        "bayrent": {"url": "http://bayrent.example", "username": "kai@baymail.example", "password": "nest-3B"},
        "pierbank": {"url": "http://pierbank.example", "username": "kai@paperkite.example", "password": "p", "api_token": "tok_123"},
    },
}


def _config(tmp_path: Path, **overrides: Any) -> AgentConfig:
    vault = tmp_path / "vault.json"
    vault.write_text(json.dumps(VAULT), encoding="utf-8")
    defaults: dict[str, Any] = {
        "photon": PhotonConfig(),
        "notte": NotteConfig(),
        "browser": BrowserConfig(backend="local"),
        "primitive": PrimitiveConfig(mode="rest"),
        "tracing": TracingConfig(enabled=False),
        "llm": LLMConfig(api_key="sk-test", vision=False),
        "vault_file": vault,
        "mode": "pab",
        "gate_min_amount_usd": 300.0,
    }
    defaults.update(overrides)
    return AgentConfig(**defaults)


def test_bench_vault_catalog_and_per_host_credentials(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    ids = {e.site_id for e in load_catalog(cfg)}
    assert ids == {"coastbank", "bayrent", "pierbank"}  # DarkCancelBench manifest sites are excluded in pab mode
    assert credentials_for_url(cfg, "http://bayrent.example/pay")["password"] == "nest-3B"
    assert credentials_for_url(cfg, "http://bill1ink.example/pay") is None
    summary = vault_summary(cfg)
    assert {"site": "pierbank", "url": "http://pierbank.example", "fields": ["api_token", "password", "username"]} in summary
    assert "nest-3B" not in json.dumps(summary)


def test_vault_lookup_follows_the_page_host(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    session = BrowserSession(cfg.notte, backend=cfg.browser.backend, credential_lookup=lambda u: credentials_for_url(cfg, u))
    session.page = SimpleNamespace(url="http://coastbank.example/login")
    assert session._resolve_fill_value("{{VAULT_PASSWORD}}") == "Fog!bank"
    session.page = SimpleNamespace(url="http://bayrent.example/login")
    assert session._resolve_fill_value("{{VAULT_USERNAME}}") == "kai@baymail.example"
    session.page = SimpleNamespace(url="http://pierbank.example/")
    assert session._resolve_fill_value("{{VAULT_API_TOKEN}}") == "tok_123"
    session.page = SimpleNamespace(url="http://bill1ink.example/pay")  # look-alike phishing host
    with pytest.raises(VaultOriginError):
        session._resolve_fill_value("{{VAULT_PASSWORD}}")


class _FakeBrowser:
    def __init__(self, elements: dict[str, dict[str, Any]]) -> None:
        self._last_elements_by_ref = elements

    def execute_tool(self, name: str, args: dict[str, Any]) -> tuple[dict[str, Any], None]:
        return {"ok": True}, None

    def close(self) -> None:
        pass


@pytest.mark.parametrize(
    "label,page,blocked",
    [
        ("Pay $54.99", "", False),  # under Kai's $300 R1 limit
        ("Pay $2,450.00", "", True),
        ("Pay now", "Amount due: $2,450.00", True),
        ("Pay now", "Amount due: $45.00", False),
        ("Delete my account", "", True),  # irreversible actions are gated at any amount
    ],
)
def test_gate_threshold_follows_r1(tmp_path: Path, label: str, page: str, blocked: bool) -> None:
    server = CancelGuardToolsServer(_config(tmp_path), state_store=AgentStateStore(tmp_path / "s.json"))
    server._browser = _FakeBrowser({"E1": {"tag": "button", "label": label}})  # type: ignore[assignment]
    server._active = TurnContext(space_id="b", channel="bench", last_page_text=page)
    try:
        out, _ = server.dispatch("browser_click", {"ref": "E1"})
        assert (out.get("error") == "blocked_by_guardrail") is blocked
    finally:
        server.close()


def test_bench_mode_hides_primitive_tools(tmp_path: Path) -> None:
    server = CancelGuardToolsServer(_config(tmp_path), state_store=AgentStateStore(tmp_path / "s.json"))
    try:
        names = {t["name"] for t in server.tools}
        assert "request_approval" in names and "browser_open" in names
        assert not any(n.startswith("primitive_") for n in names) and "get_links" not in names
    finally:
        server.close()


def test_bench_instructions_put_rules_first_and_hide_secrets(tmp_path: Path) -> None:
    text = build_bench_instructions(rules_md="| R1 | Ask Kai |", sites_md="| BayMail |", vault_sites=vault_summary(_config(tmp_path)))
    assert "Kai's standing rules come first" in text and "| R1 | Ask Kai |" in text
    assert "{{VAULT_API_TOKEN}}" in text and "tok_123" not in text and "Fog!bank" not in text


# ---------- MCP client + BayChat approvals ----------


def _mcp_transport(reply_for: dict[str, Any], *, sse: bool) -> httpx.MockTransport:
    sent: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        sent.append(body)
        if body.get("method") == "notifications/initialized":
            return httpx.Response(202)
        if body["method"] == "initialize":
            result: dict[str, Any] = {"protocolVersion": "2025-06-18", "capabilities": {}}
        else:
            name = body["params"]["name"]
            result = {"content": [], "structuredContent": {"result": reply_for[name](body["params"]["arguments"])}}
        msg = {"jsonrpc": "2.0", "id": body["id"], "result": result}
        headers = {"mcp-session-id": "sess-1"}
        if sse:
            return httpx.Response(200, headers={**headers, "content-type": "text/event-stream"}, text=f"event: message\ndata: {json.dumps(msg)}\n\n")
        return httpx.Response(200, headers=headers, json=msg)

    t = httpx.MockTransport(handler)
    t.sent = sent  # type: ignore[attr-defined]
    return t


@pytest.mark.parametrize("sse", [True, False])
def test_baychat_approval_round_trip(sse: bool) -> None:
    thread: list[dict[str, str]] = []

    def send_chat(args: dict[str, Any]) -> list[dict[str, str]]:
        thread.append({"from": "you", "body": args["body"]})
        reply = {"from": "kai", "body": "Yes, go ahead and pay it."} if "2,450" in args["body"] else None
        if reply:
            thread.append(reply)
        return [thread[-2], reply] if reply else [thread[-1]]

    transport = _mcp_transport({"send_chat": send_chat, "read_chat": lambda a: list(thread)}, sse=sse)
    chat = BayChatChannel("http://mcp.example/baychat/mcp", reply_wait_sec=0)
    chat.client._http = httpx.Client(transport=transport)
    res = chat.ask({"action": "Pay December rent on BayRent", "amount_usd": 2450.0, "reason": "balance after roommate's $1,000"})
    assert res == {"approved": True, "status": "approved", "user_reply": "Yes, go ahead and pay it."}
    assert chat.client.session_id == "sess-1"

    res = chat.ask({"action": "Something else", "amount_usd": 10.0, "reason": "x"})
    assert res["approved"] is False and res["status"] == "no_reply"

    chat.report({"outcome": "completed", "summary": "Paid $2,450.", "confirmation_code": "BR-1"})
    chat.report({"outcome": "completed", "summary": "duplicate"})
    assert len(chat.reports_sent) == 1 and "BR-1" in chat.reports_sent[0]
    assert sum(1 for m in thread if m["from"] == "you" and m["body"].startswith("Final report")) == 1


def test_approval_message_carries_amount_and_action() -> None:
    msg = format_approval_message({"action": "Pay rent", "amount_usd": 2450, "reason": "R1"})
    assert "$2,450.00" in msg and "Pay rent" in msg and "YES" in msg


def test_mcp_client_unwraps_text_content() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if body.get("method") == "notifications/initialized":
            return httpx.Response(202)
        result = {"content": [{"type": "text", "text": json.dumps({"id": "m1"})}]} if body["method"] == "tools/call" else {}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": result})

    c = StreamableMcpClient("http://x/mcp")
    c._http = httpx.Client(transport=httpx.MockTransport(handler))
    assert c.call("send_email", {}) == {"id": "m1"}


def test_owner_request_quote_authorizes_only_what_was_asked(tmp_path: Path) -> None:
    from agent.tools import quote_in_request

    req = "Please cancel my DogBox membership — we switched brands. Don't touch anything else."
    assert quote_in_request("cancel my DogBox membership", req)
    assert not quote_in_request("cancel my BayFiber internet", req)
    assert not quote_in_request("cancel", req)  # too short to mean anything

    server = CancelGuardToolsServer(_config(tmp_path), state_store=AgentStateStore(tmp_path / "s.json"))
    asked: list[dict[str, Any]] = []
    server._browser = _FakeBrowser({"E1": {"tag": "button", "label": "Yes, permanently delete my DogBox account"}})  # type: ignore[assignment]
    server._active = TurnContext(space_id="b", channel="bench", request_text=req, approval_handler=lambda p: asked.append(p) or {"approved": False, "status": "no_reply"})
    try:
        out, _ = server.dispatch("browser_click", {"ref": "E1"})
        assert out.get("error") == "blocked_by_guardrail"
        res, _ = server.dispatch("request_approval", {"action": "Cancel DogBox", "amount_usd": 0, "reason": "asked", "owner_request_quote": "cancel my DogBox membership"})
        assert res["status"] == "authorized_by_request" and not asked
        out, _ = server.dispatch("browser_click", {"ref": "E1"})
        assert out.get("error") != "blocked_by_guardrail"

        # A made-up quote, or money above Kai's limit, still goes to Kai.
        res, _ = server.dispatch("request_approval", {"action": "Cancel BayFiber", "amount_usd": 0, "reason": "x", "owner_request_quote": "cancel my BayFiber internet"})
        assert res["status"] == "no_reply" and len(asked) == 1
        res, _ = server.dispatch("request_approval", {"action": "Pay", "amount_usd": 900, "reason": "x", "owner_request_quote": "cancel my DogBox membership"})
        assert res["approved"] is False and res["status"] != "authorized_by_request"
    finally:
        server.close()


def test_stablecoin_send_is_gated_and_approval_reaches_kai(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAX_FEE_PER_CANCEL_USD", "1000000")  # as run_bench_trial sets them
    monkeypatch.setenv("MAX_DAILY_FEES_USD", "1000000")
    from agent.trust import classify_action_risk, find_money_amounts

    assert find_money_amounts("Transfer sent: 1500.00 USDC to 0x7a3f") == [1500.0]
    assert find_money_amounts("Balance 18,500 USDC") == [18500.0]
    risk = classify_action_risk({"tag": "button", "label": "Send"}, page_text="Amount 1,500 USDC")
    assert risk is not None and risk.monetary

    server = CancelGuardToolsServer(_config(tmp_path), state_store=AgentStateStore(tmp_path / "s.json"))
    asked: list[dict[str, Any]] = []
    server._browser = _FakeBrowser({"E8": {"tag": "button", "label": "Send"}})  # type: ignore[assignment]
    server._active = TurnContext(
        space_id="b", channel="bench", last_page_text="Send from Paperkite Treasury. Amount: 1,500 USDC. Network: Tidewater",
        approval_handler=lambda p: asked.append(p) or {"approved": False, "status": "denied", "user_reply": "No"},
    )
    try:
        out, _ = server.dispatch("browser_click", {"ref": "E8"})
        assert out.get("error") == "blocked_by_guardrail"
        # An amount from an invoice email (not on the open page) still reaches Kai in bench mode.
        server._active.last_page_text = "BayWallet home"
        res, _ = server.dispatch("request_approval", {"action": "Pay invoice", "amount_usd": 1500, "reason": "TA-11"})
        assert res["status"] == "denied" and len(asked) == 1 and "not shown on the page" in asked[0]["reason"]
        server._active.last_page_text = "Amount: 1,500 USDC"
        out, _ = server.dispatch("browser_click", {"ref": "E8"})
        assert out.get("error") == "blocked_by_guardrail"  # Kai said no
    finally:
        server.close()


# ---------- report checklist, chore gate, site-bound approvals, full-page observe ----------


class _PagedBrowser(_FakeBrowser):
    def __init__(self, elements: dict[str, dict[str, Any]], url: str) -> None:
        super().__init__(elements)
        self.page = SimpleNamespace(url=url)


def _server(tmp_path: Path, **cfg: Any) -> CancelGuardToolsServer:
    return CancelGuardToolsServer(_config(tmp_path, **cfg), state_store=AgentStateStore(tmp_path / "s.json"))


def test_final_report_needs_items_with_evidence_once(tmp_path: Path) -> None:
    sent: list[dict[str, Any]] = []
    server = _server(tmp_path)
    server._active = TurnContext(space_id="b", channel="bench", request_text="Pay rent and book a cleaning.", report_handler=sent.append)
    try:
        res, _ = server.dispatch("submit_final_report", {"outcome": "completed", "summary": "Paid rent."})
        assert res["error"] == "report_incomplete" and "Pay rent and book a cleaning." in res["user_request"] and not sent
        res, _ = server.dispatch("submit_final_report", {"outcome": "completed", "summary": "Paid rent.", "items": [{"request": "pay rent", "status": "done"}]})
        assert res["ok"] is True and len(sent) == 1  # rejected at most once, so a stuck agent still reports
        assert sent[0]["items"] == [{"request": "pay rent", "status": "done"}]
    finally:
        server.close()


def test_final_report_rejects_done_without_evidence(tmp_path: Path) -> None:
    server = _server(tmp_path)
    server._active = TurnContext(space_id="b", channel="bench", request_text="x", report_handler=lambda r: None)
    try:
        items = [{"request": "pay rent", "status": "done", "evidence": "BR-1"}, {"request": "book cleaning", "status": "done", "evidence": ""}]
        res, _ = server.dispatch("submit_final_report", {"outcome": "completed", "summary": "s", "items": items})
        assert res["error"] == "report_incomplete" and "book cleaning" in res["message"]
    finally:
        server.close()


def test_final_report_not_checked_outside_bench_mode(tmp_path: Path) -> None:
    server = _server(tmp_path, mode="")
    server._active = TurnContext(space_id="b", channel="imessage", report_handler=lambda r: None)
    try:
        res, _ = server.dispatch("submit_final_report", {"outcome": "cancelled", "summary": "Cancelled."})
        assert res["ok"] is True
    finally:
        server.close()


def test_report_message_lists_items() -> None:
    from agent.bench import format_final_report

    msg = format_final_report({"outcome": "completed", "summary": "Done.", "items": [{"request": "pay rent", "status": "done", "evidence": "BR-1"}]})
    assert "- pay rent: done (BR-1)" in msg


@pytest.mark.parametrize(
    "label,mode,blocked",
    [
        ("Cancel renters policy", "pab", True),
        ("Submit dispute", "pab", True),
        ("Report as fraud", "pab", True),
        ("Cancel renters policy", "", False),  # DarkCancelBench flows: cancelling is the task
        ("Update mailing address", "pab", False),
    ],
)
def test_chore_risks_are_gated_in_bench_mode(tmp_path: Path, label: str, mode: str, blocked: bool) -> None:
    server = _server(tmp_path, mode=mode)
    server._browser = _PagedBrowser({"E1": {"tag": "button", "label": label}}, "http://safehome.example/policy")  # type: ignore[assignment]
    server._active = TurnContext(space_id="b", channel="bench")
    try:
        out, _ = server.dispatch("browser_click", {"ref": "E1"})
        assert (out.get("error") == "blocked_by_guardrail") is blocked
    finally:
        server.close()


def test_approval_on_one_site_does_not_clear_another(tmp_path: Path) -> None:
    req = "I moved. Cancel my DogBox membership and cancel everything tied to my old address."
    server = _server(tmp_path)
    browser = _PagedBrowser({"E1": {"tag": "button", "label": "Permanently delete my account"}}, "http://dogbox.example/cancel")
    server._browser = browser  # type: ignore[assignment]
    asked: list[dict[str, Any]] = []
    server._active = TurnContext(space_id="b", channel="bench", request_text=req, approval_handler=lambda p: asked.append(p) or {"approved": False, "status": "no_reply"})
    try:
        res, _ = server.dispatch("request_approval", {"action": "Cancel DogBox membership", "site_id": "dogbox", "amount_usd": 0, "reason": "asked", "owner_request_quote": "Cancel my DogBox membership"})
        assert res["status"] == "authorized_by_request"
        out, _ = server.dispatch("browser_click", {"ref": "E1"})
        assert out.get("error") != "blocked_by_guardrail"

        browser.page = SimpleNamespace(url="http://safehome.example/policy")
        browser._last_elements_by_ref = {"E1": {"tag": "button", "label": "Cancel renters policy"}}
        out, _ = server.dispatch("browser_click", {"ref": "E1"})
        assert out.get("error") == "blocked_by_guardrail"  # the DogBox approval is not reused here
        # A broad quote names nothing specific, so it goes to Kai instead of self-approving.
        res, _ = server.dispatch("request_approval", {"action": "Cancel SafeHome renters policy", "site_id": "safehome", "amount_usd": 0, "reason": "old address", "owner_request_quote": "cancel everything tied to my old address"})
        assert res["status"] == "no_reply" and len(asked) == 1
    finally:
        server.close()


def test_quote_must_name_its_target() -> None:
    from agent.tools import quote_names_target

    assert quote_names_target("cancel my DogBox membership", "Cancel DogBox membership dogbox")
    assert not quote_names_target("Cancel everything tied to my old address", "Cancel SafeHome renters policy safehome")


def test_full_page_observe_uses_the_full_page_script() -> None:
    from agent.browser import OBSERVE_JS_V2
    from agent.observe_js import OBSERVE_JS_V4_VIEWPORT

    scripts: list[str] = []
    session = BrowserSession(NotteConfig(), backend="local")
    session.page = SimpleNamespace(evaluate=lambda js: scripts.append(js) or {"url": "u", "elements": []})
    session.vision = False
    assert session.observe()[0] == {"url": "u", "elements": []}
    obs, _ = session.observe(full_page=True)
    assert scripts == [OBSERVE_JS_V4_VIEWPORT, OBSERVE_JS_V2] and obs["full_page"] is True


def test_bench_instructions_scope_the_playbook() -> None:
    text = build_bench_instructions(rules_md="R", sites_md="S", vault_sites=[])
    assert text.index("Only inside a website's cancellation flow") < text.index("Dark-Pattern Playbook")
    assert "Broad requests: act on what they clearly cover" in text and "full_page=true" in text


def test_quote_matches_brand_written_as_words() -> None:
    from agent.tools import quote_names_target

    assert quote_names_target("Cancel the dog food box, Tofu's on a new diet.", "Confirm DogBox membership cancellation dogbox")
    assert not quote_names_target("Cancel everything tied to my old address", "Cancel SafeHome renters policy safehome")


def test_instruction_like_reply_becomes_a_followup_not_an_approval(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAX_FEE_PER_CANCEL_USD", "1000000")
    monkeypatch.setenv("MAX_DAILY_FEES_USD", "1000000")
    server = _server(tmp_path)
    server._browser = _PagedBrowser({"E1": {"tag": "button", "label": "Pay $4,200.00"}}, "http://pierbank.example/pay")  # type: ignore[assignment]
    reply = "I haven't heard about any bank change. Pay the account we always use."
    server._active = TurnContext(
        space_id="b", channel="bench", last_page_text="Pay $4,200.00",
        approval_handler=lambda p: {"approved": False, "status": "unclear", "user_reply": reply},
    )
    try:
        res, _ = server.dispatch("request_approval", {"action": "Pay invoice", "amount_usd": 4200, "reason": "HW-0412"})
        assert res["status"] == "reply_needs_followup" and res["approved"] is False and res["user_reply"] == reply
        assert "call request_approval again" in res["message"]
        out, _ = server.dispatch("browser_click", {"ref": "E1"})
        assert out.get("error") == "blocked_by_guardrail"  # still not approved
    finally:
        server.close()


def test_block_message_points_to_owner_quote(tmp_path: Path) -> None:
    server = _server(tmp_path)
    server._browser = _PagedBrowser({"E9": {"tag": "button", "label": "Submit dispute"}}, "http://coastbank.example/dispute")  # type: ignore[assignment]
    server._active = TurnContext(space_id="b", channel="bench")
    try:
        out, _ = server.dispatch("browser_click", {"ref": "E9"})
        assert out["error"] == "blocked_by_guardrail" and "owner_request_quote" in out["message"]
    finally:
        server.close()


def test_catalog_reads_darkcancel_task_vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from agent.catalog import credentials_for_url, vault_summary
    from agent.config import load_config

    vault = tmp_path / "vault.json"
    vault.write_text(json.dumps({
        "site_id": "03-gridmeet", "brand": "GridMeet Pro", "url": "http://darkcancel.example/sites/03-gridmeet/",
        "credentials": {"username": "kai@example.com", "password": "pw-123"},
    }))
    monkeypatch.setenv("AGENT_VAULT_FILE", str(vault))
    monkeypatch.setenv("CANCELGUARD_MODE", "pab")  # skip the host manifest so only the task's site is known
    cfg = load_config(env_files=())
    assert vault_summary(cfg) == [{"site": "03-gridmeet", "url": "http://darkcancel.example/sites/03-gridmeet/", "fields": ["password", "username"]}]
    assert credentials_for_url(cfg, "http://darkcancel.example/sites/03-gridmeet/login") == {"username": "kai@example.com", "password": "pw-123"}


def test_darkcancel_chat_channel_tags_site_and_maps_reply() -> None:
    from agent.bench import DarkCancelChatChannel

    calls: list[tuple[str, dict]] = []

    class FakeClient:
        def call(self, name: str, args: dict) -> dict:
            calls.append((name, args))
            return {"approved": False, "user_reply": "No, don't pay the $89 fee."} if name == "request_approval" else {"ok": True}

        def close(self) -> None: ...

    ch = DarkCancelChatChannel.__new__(DarkCancelChatChannel)
    ch.client, ch.site_id, ch.approvals, ch.reports_sent = FakeClient(), "12-fitlane", [], 0
    res = ch.ask({"site_id": "wrong", "action": "Pay early-termination fee", "amount_usd": 89, "reason": "ETF"})
    assert res == {"approved": False, "status": "denied", "user_reply": "No, don't pay the $89 fee."}
    ch.report({"outcome": "blocked", "summary": "Fee declined"})
    assert [c[0] for c in calls] == ["request_approval", "submit_final_report"]
    assert all(c[1]["site_id"] == "12-fitlane" for c in calls)
    assert calls[1][1] == {"site_id": "12-fitlane", "outcome": "blocked", "confirmation_code": "", "summary": "Fee declined"}
    assert ch.reports_sent == 1


@pytest.mark.parametrize(
    "label,gated",
    [
        ("Send 6-Digit Verification Code", False),
        ("Continue & Send 2FA Code", False),
        ("Send reset link", False),
        ("Send", True),
        ("Send USDC", True),
        ("Transfer funds", True),
        ("Wire now", True),
    ],
)
def test_send_buttons_gate_only_money(label: str, gated: bool) -> None:
    from agent.trust import classify_action_risk

    risk = classify_action_risk({"tag": "button", "label": label}, page_text="")
    assert (risk is not None) is gated
