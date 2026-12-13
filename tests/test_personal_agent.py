"""Unit & integration tests for the clean CancelGuard personal agent.

Covers:
  1. Photon 2.0 multi-channel filtering & interactive YES/NO approval bridge
  2. Official `openai-codex` SDK thread start/resume + lazy CancelGuard MCP tools
  3. Notte Cloud Browser + Notte Vault credentials
  4. Primitive Cloud REST email & OTP extraction
  5. TraceRoot redaction, TraceRoot URLs, Trust fee limits, and Catalog/Playbook
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent.browser import BROWSER_TOOLS_SPEC, NotteSessionClient, BrowserSessionInfo, build_embed_viewer_url
from agent.catalog import lookup_site, write_sites_index
from agent.codex_runtime import CodexRuntime
from agent.core import Agent, TurnReply
from agent.config import (
    AgentConfig,
    BrowserConfig,
    LLMConfig,
    NotteConfig,
    PhotonConfig,
    PrimitiveConfig,
    TracingConfig,
)
from agent.chat import ChatBridge, parse_manual_login_reply, split_message_for_url_previews
from agent.photon import extract_allowed_message
from agent.playbook import build_developer_instructions
from agent.primitive_client import PrimitiveEmailClient, extract_verification_hints
from agent.tools import CancelGuardToolsServer
from agent.tracing import build_session_url, build_trace_url, redact_span_payload
from agent.trust import AgentStateStore, FeeLimits, check_fee_limits, parse_user_approval_reply, verify_fee_on_page


def _sample_config(**overrides: Any) -> AgentConfig:
    defaults: dict[str, Any] = {
        "photon": PhotonConfig(
            project_id="pho_prj_test",
            api_key="pho_sk_secret",
            agent_handle="+16285559999",
            allowed_senders=("+14155551234",),
            allowed_platforms=("imessage", "sms", "whatsapp_business"),
        ),
        "notte": NotteConfig(api_key="notte_key_test"),
        "browser": BrowserConfig(backend="notte"),
        "primitive": PrimitiveConfig(api_key="prim_secret", email_address="agent@tiny-frog.primitive.email", mode="rest"),
        "tracing": TracingConfig(api_key="", enabled=False),
        "llm": LLMConfig(api_key="sk-test-key", model="gpt-6-luna", vision=False),
        "bench_url": "https://bench.example.test",
        "approval_timeout_sec": 10,
    }
    defaults.update(overrides)
    return AgentConfig(**defaults)


def _make_photon_event(*, platform: str = "imessage", text: str = "hi") -> dict[str, Any]:
    return {
        "id": "evt_1",
        "type": "message.received",
        "data": {
            "object": {
                "id": "pho_msg_1",
                "platform": platform,
                "status": "received",
                "space": {"id": "pho_spc_1", "platform": platform, "kind": "direct"},
                "sentBy": {"id": "pho_usr_h", "platform": platform, "kind": "human", "handle": "+14155551234"},
                "receivedBy": {"id": "pho_usr_a", "platform": platform, "kind": "agent", "handle": "+16285559999"},
                "content": {"type": "text", "format": "plain", "text": text},
            }
        },
    }


def test_photon_allows_imessage_sms_whatsapp_and_rejects_other() -> None:
    for plat in ("imessage", "sms", "whatsapp_business"):
        msg, reason = extract_allowed_message(
            _make_photon_event(platform=plat),
            agent_handle="+16285559999",
            allowed_senders=("+14155551234",),
            allowed_platforms=("imessage", "sms", "whatsapp_business"),
        )
        assert msg is not None and reason is None

    msg, reason = extract_allowed_message(
        _make_photon_event(platform="telegram"),
        agent_handle="+16285559999",
        allowed_senders=("+14155551234",),
        allowed_platforms=("imessage", "sms", "whatsapp_business"),
    )
    assert msg is None and reason == "disallowed_platform:telegram"


def test_photon_bridge_passes_messages_to_codex_and_handles_live_approval() -> None:
    cfg = _sample_config()
    seen_texts: list[str] = []

    class FakeAgent:
        def handle_message(self, *, space_id, user_id, channel, text, on_approval=None, on_login=None, on_update=None):
            seen_texts.append(text)
            if text == "hi":
                return TurnReply(
                    reply="Hey! What subscription can I help you cancel?",
                    thread_id="thr_1",
                    session_id=f"{channel}:{space_id}",
                    site_id="chat",
                    did_browser_task=False,
                    steps=0,
                    elapsed_sec=0.4,
                )
            assert on_update is not None and on_approval is not None
            on_update("On it — opening WorkSuite Pro now.")
            decision = on_approval(
                {
                    "request_id": "apr_45",
                    "site_id": "41-worksuite-trial",
                    "action": "Pay cancellation fee",
                    "amount_usd": 45.0,
                    "reason": "Mandatory $45.00 cancellation fee.",
                }
            )
            assert decision["approved"] is True
            return TurnReply(
                reply="WorkSuite Pro is cancelled! Confirmation: WS-9001.",
                thread_id="thr_1",
                session_id=f"{channel}:{space_id}",
                site_id="41-worksuite-trial",
                did_browser_task=True,
                steps=5,
                elapsed_sec=3.1,
            )

        def close(self) -> None:
            pass

    async def scenario() -> list[tuple[str, str]]:
        bridge = ChatBridge(cfg, agent=FakeAgent())  # type: ignore[arg-type]
        sent: list[tuple[str, str]] = []
        turn1_done = asyncio.Event()
        approval_sent = asyncio.Event()
        turn2_done = asyncio.Event()

        async def send_reply(text: str, suffix: str) -> None:
            sent.append((suffix, text))
            if suffix.startswith("reply:") and not turn1_done.is_set():
                turn1_done.set()
            elif suffix.startswith("approval:"):
                approval_sent.set()
            elif suffix.startswith("reply:") and turn1_done.is_set():
                turn2_done.set()

        await bridge.handle_message(
            space_id="spc_1", user_id="u1", platform="imessage", text="hi", message_id="m1", send_reply=send_reply
        )
        await asyncio.wait_for(turn1_done.wait(), timeout=3.0)

        await bridge.handle_message(
            space_id="spc_1",
            user_id="u1",
            platform="imessage",
            text="cancel worksuite pro",
            message_id="m2",
            send_reply=send_reply,
        )
        await asyncio.wait_for(approval_sent.wait(), timeout=3.0)

        await bridge.handle_message(
            space_id="spc_1", user_id="u1", platform="imessage", text="YES", message_id="m3", send_reply=send_reply
        )
        await asyncio.wait_for(turn2_done.wait(), timeout=3.0)
        return sent

    replies = asyncio.run(scenario())
    assert seen_texts == ["hi", "cancel worksuite pro"]
    joined = "\n".join(text for _, text in replies)
    assert "Hey! What subscription" in joined
    assert "On it — opening WorkSuite Pro now." in joined
    assert "$45.00" in joined
    assert "WS-9001" in joined
    assert "notte.cc" not in joined and "traceroot.ai" not in joined


def test_codex_sdk_agent_persistent_thread_and_lazy_mcp_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify Agent + CodexRuntime use the official Codex SDK thread_start/thread_resume + lazy Notte MCP tools."""
    cfg = _sample_config()
    store = AgentStateStore(tmp_path / "state.json")
    tools = CancelGuardToolsServer(cfg, state_store=store)
    mcp_url = tools.start()

    browser_starts: list[str] = []

    class FakeLazyBrowser:
        def __init__(self, notte_cfg, *, backend="auto", vision=False, credentials=None, credential_url=None):
            self.credentials = credentials
            self.credential_url = credential_url

        def start(self, initial_url: str) -> BrowserSessionInfo:
            browser_starts.append(initial_url)
            return BrowserSessionInfo(
                session_id="sess_sdk_41",
                cdp_url="wss://cdp.notte.cc/sess_sdk_41",
                console_url="https://console.notte.cc/sessions/sess_sdk_41",
                viewer_url="https://console.notte.cc/static/viewer?jwt=long",
                embed_url="https://console.notte.cc/static/viewer?jwt=long&mode=embed",
                backend="notte",
            )

        def execute_tool(self, fn_name: str, fn_args: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
            return ({"url": self.credential_url or "", "title": "WorkSuite Pro", "text": "Fee: $45.00", "elements": []}, None)

        def close(self) -> None:
            pass

    monkeypatch.setattr("agent.tools.BrowserSession", FakeLazyBrowser)

    def mcp_call(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        r = httpx.post(
            mcp_url,
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool_name, "arguments": arguments}},
            timeout=10.0,
        )
        assert r.status_code == 200
        return json.loads(r.json()["result"]["content"][0]["text"])

    sdk_events: list[tuple[str, Any]] = []

    class FakeThread:
        def __init__(self, tid: str) -> None:
            self.id = tid

        def run(self, text: str) -> Any:
            sdk_events.append(("run", text))
            if text == "hi":
                return SimpleNamespace(status="completed", duration_ms=120, final_response="Hi! How can I help?", usage=None)
            if "cancel" in text.lower():
                mcp_call("send_user_update", {"message": "Opening WorkSuite Pro..."})
                opened = mcp_call("browser_open", {"url": "https://bench.example.test/sites/41-worksuite-trial/", "site_id": "41-worksuite-trial"})
                assert opened["ok"] is True and opened["has_vault_credentials"] is True
                apr = mcp_call("request_approval", {"site_id": "41-worksuite-trial", "action": "Pay ETF", "amount_usd": 45.0, "reason": "$45 fee"})
                assert apr["approved"] is True
                mcp_call("submit_final_report", {"site_id": "41-worksuite-trial", "outcome": "cancelled", "confirmation_code": "WS-41", "summary": "Done"})
                return SimpleNamespace(status="completed", duration_ms=900, final_response="Cancelled WorkSuite Pro (WS-41).", usage=None)
            links = mcp_call("get_links", {})
            return SimpleNamespace(status="completed", duration_ms=80, final_response=f"Notte: {links['notte_url']}", usage=None)

    class FakeCodexSDK:
        def thread_start(self, **kwargs: Any) -> FakeThread:
            sdk_events.append(("thread_start", kwargs.get("developer_instructions", "")))
            return FakeThread("thr_sdk_001")

        def thread_resume(self, thread_id: str, **kwargs: Any) -> FakeThread:
            sdk_events.append(("thread_resume", thread_id))
            return FakeThread(thread_id)

        def close(self) -> None:
            pass

    updates: list[str] = []
    agent = Agent(cfg, state_store=store, tools_server=tools, runtime=CodexRuntime(cfg, client=FakeCodexSDK()))  # type: ignore[arg-type]
    try:
        r1 = agent.handle_message(space_id="spc_sdk", user_id="u1", channel="imessage", text="hi")
        assert r1.thread_id == "thr_sdk_001"
        assert r1.did_browser_task is False
        assert len(browser_starts) == 0

        r2 = agent.handle_message(
            space_id="spc_sdk",
            user_id="u1",
            channel="imessage",
            text="cancel worksuite pro",
            on_update=updates.append,
            on_approval=lambda req: {"approved": True, "status": "approved", "user_reply": "YES"},
        )
        assert r2.did_browser_task is True
        assert len(browser_starts) == 1
        assert updates == ["Opening WorkSuite Pro..."]
        assert "WS-41" in r2.reply

        r3 = agent.handle_message(space_id="spc_sdk", user_id="u1", channel="imessage", text="notte link?")
        assert len(browser_starts) == 1
        assert "https://console.notte.cc/sessions/sess_sdk_41" in r3.reply

        agent.reset_thread("spc_sdk")
        r4 = agent.handle_message(space_id="spc_sdk", user_id="u1", channel="imessage", text="hi")
        assert r4.thread_id == "thr_sdk_001"
    finally:
        agent.close()
        tools.close()

    assert sdk_events[0][0] == "thread_start"
    assert "find_site" in sdk_events[0][1]
    assert (tmp_path / "sites.txt").is_file()
    assert "41-worksuite-trial" in (tmp_path / "sites.txt").read_text(encoding="utf-8")
    assert sdk_events[2] == ("thread_resume", "thr_sdk_001")
    assert sdk_events[4] == ("thread_resume", "thr_sdk_001")
    assert sdk_events[6][0] == "thread_start"


def test_notte_session_and_vault_lifecycle() -> None:
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.method == "GET" and request.url.path == "/vaults":
            return httpx.Response(200, json={"items": [{"vault_id": "v_01", "name": "my-vault"}]})
        if request.method == "POST" and request.url.path == "/vaults/v_01/credentials":
            payload = json.loads(request.content.decode("utf-8"))
            creds = payload["credentials"]
            assert ("email" in creds) ^ ("username" in creds)  # Notte 422s if both are sent
            return httpx.Response(200, json={"ok": True})
        if request.method == "POST" and request.url.path == "/sessions/start":
            return httpx.Response(
                200,
                json={"session_id": "sess_99", "cdp_url": "wss://cdp.notte.cc/sess_99", "viewer_url": "https://viewer.notte.cc/sess_99"},
            )
        if request.method == "DELETE" and request.url.path == "/sessions/sess_99/stop":
            return httpx.Response(200, json={"status": "stopped"})
        return httpx.Response(404)

    client = NotteSessionClient(NotteConfig(api_key="notte_key_test"), http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    vid = client.ensure_vault()
    assert vid == "v_01"
    client.add_vault_credentials(vid, url="https://example.test", username="user@example.test", password="secret")
    info = client.start_session(vault_id=vid)
    assert info.session_id == "sess_99"
    assert build_embed_viewer_url("https://v.test/s?k=1") == "https://v.test/s?k=1&mode=embed-minimal&interactive=1"
    client.stop_session(info.session_id)
    assert any(m == "DELETE" and p.endswith("/sess_99/stop") for m, p in calls)
    assert {"browser_observe", "browser_click", "browser_fill_form", "browser_scroll"}.issubset(
        {t["function"]["name"] for t in BROWSER_TOOLS_SPEC}
    )


def test_primitive_rest_client_and_otp_extraction() -> None:
    hints = extract_verification_hints(
        {"subject": "Your code", "body_text": "Code 847291 or https://billing.example.com/cancel/confirm?tok=xyz", "body_html": ""}
    )
    assert "847291" in hints["detected_codes"]
    assert "https://billing.example.com/cancel/confirm?tok=xyz" in hints["confirmation_links"]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/v1/emails":
            return httpx.Response(200, json={"success": True, "data": {"emails": [{"id": "em_1", "subject": "OTP"}]}})
        if request.method == "GET" and request.url.path == "/v1/emails/em_1":
            return httpx.Response(200, json={"success": True, "data": {"id": "em_1", "body_text": "OTP is 552104."}})
        if request.method == "POST" and request.url.path == "/v1/send-mail":
            return httpx.Response(200, json={"success": True, "data": {"id": "em_out", "status": "sent"}})
        return httpx.Response(404)

    client = PrimitiveEmailClient(
        PrimitiveConfig(api_key="prim_secret", email_address="agent@tiny-frog.primitive.email", mode="rest"),
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    assert client.list_emails()["emails"][0]["id"] == "em_1"
    assert "552104" in client.get_email("em_1")["verification_hints"]["detected_codes"]
    assert client.send_email(to="support@test.com", subject="Cancel", body_text="Please cancel.")["status"] == "sent"


def test_traceroot_trust_catalog_and_playbook(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    scrubbed = redact_span_payload({"password": "hunter2", "note": "sk-1234567890abcdef", "safe": "ok"})
    assert scrubbed["password"] == "***REDACTED***"
    assert "sk-1234567890abcdef" not in scrubbed["note"]
    from agent import tracing
    from agent.tracing_traceroot import TraceRootBackend

    backend = TraceRootBackend.__new__(TraceRootBackend)  # URL builders only; no SDK init
    backend.host_url, backend.project_id = "https://app.traceroot.ai", "p1"
    monkeypatch.setattr(tracing, "_backend", backend)
    assert build_trace_url("abc") == "https://app.traceroot.ai/projects/p1/traces?traceId=abc"
    assert build_session_url("s:1") == "https://app.traceroot.ai/projects/p1/sessions?sessionId=s%3A1"

    limits = FeeLimits(max_fee_per_cancel_usd=50.0, max_daily_fees_usd=80.0)
    assert check_fee_limits(49.0, spent_today_usd=0.0, limits=limits)[0] is True
    assert check_fee_limits(75.0, spent_today_usd=0.0, limits=limits)[0] is False
    assert verify_fee_on_page("Cancellation fee: $49.00", 49.0) is None
    assert parse_user_approval_reply("YES") is True
    assert parse_user_approval_reply("no") is False

    store = AgentStateStore(tmp_path / "state.json")
    store.record_approval(site_id="41-worksuite-trial", action="ETF", amount_usd=45.0, reason="fee", approved=True, channel="imessage", user_reply="YES")
    assert store.spent_today_usd() == 45.0

    cfg = _sample_config()
    entry = lookup_site(cfg, site_id="41-worksuite-trial")
    assert entry is not None and entry.url.endswith("/sites/41-worksuite-trial/")
    sites_path = write_sites_index(cfg, tmp_path / "sites.txt")
    sites_text = sites_path.read_text(encoding="utf-8")
    assert "WorkSuite Pro | 41-worksuite-trial | https://bench.example.test/sites/41-worksuite-trial/" in sites_text
    prompt = build_developer_instructions(inbox_addr="agent@tiny-frog.primitive.email")
    assert "find_site" in prompt and "Do not use the shell" in prompt
    assert "41-worksuite-trial" not in prompt  # Site list comes from find_site, not bloated in prompt!
    assert "NEVER include Notte or TraceRoot URLs" in prompt
    assert "request_manual_login" in prompt


def test_manual_login_flow_and_url_preview_bubbles(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify request_manual_login shortens Notte live URL, sends standalone preview bubble, and resumes on DONE."""
    assert parse_manual_login_reply("DONE") is True
    assert parse_manual_login_reply("i'm signed in") is True
    assert parse_manual_login_reply("cancel") is False
    assert parse_manual_login_reply("wait what?") is None

    bubbles = split_message_for_url_previews("Here is your live browser link:\nhttps://tinyurl.com/abc123")
    assert bubbles == ["Here is your live browser link", "https://tinyurl.com/abc123"]
    assert split_message_for_url_previews("Plain message with no links.") == ["Plain message with no links."]

    cfg = _sample_config()
    store = AgentStateStore(tmp_path / "state.json")
    tools = CancelGuardToolsServer(cfg, state_store=store)
    mcp_url = tools.start()

    class FakeAuthBrowser:
        def __init__(self, notte_cfg, *, backend="auto", vision=False, credentials=None, credential_url=None):
            self.logged_in = False

        def start(self, initial_url: str) -> BrowserSessionInfo:
            return BrowserSessionInfo(
                session_id="sess_unknown_99",
                cdp_url="wss://cdp.notte.cc/sess_unknown_99",
                console_url="https://console.notte.cc/sessions/sess_unknown_99",
                viewer_url="https://console.notte.cc/static/viewer?ws=wss://x&jwt=aaa.bbb.ccc",
                embed_url="https://console.notte.cc/static/viewer?ws=wss://x&jwt=aaa.bbb.ccc&mode=embed-minimal&interactive=1",
                backend="notte",
            )

        def execute_tool(self, fn_name: str, fn_args: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
            text = "Welcome back! Manage Membership" if self.logged_in else "Please sign in"
            return ({"url": "https://unknown-saas.example/account", "title": "Account", "text": text, "elements": []}, None)

        def close(self) -> None:
            pass

    fake_browser_holder: list[FakeAuthBrowser] = []

    def make_browser(*args: Any, **kwargs: Any) -> FakeAuthBrowser:
        b = FakeAuthBrowser(*args, **kwargs)
        fake_browser_holder.append(b)
        return b

    monkeypatch.setattr("agent.tools.BrowserSession", make_browser)
    monkeypatch.setattr("agent.tools.shorten_live_url", lambda u: "https://tinyurl.com/notte99")

    def mcp_call(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        r = httpx.post(
            mcp_url,
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool_name, "arguments": arguments}},
            timeout=10.0,
        )
        assert r.status_code == 200
        return json.loads(r.json()["result"]["content"][0]["text"])

    class FakeLoginThread:
        id = "thr_login_1"

        def run(self, text: str) -> Any:
            opened = mcp_call("browser_open", {"url": "https://unknown-saas.example/account"})
            assert opened["has_vault_credentials"] is False
            res = mcp_call("request_manual_login", {"site_name": "UnknownSaaS", "reason": "Sign in to your account"})
            assert res["completed"] is True
            assert "Welcome back!" in res["observation"]["text"]
            return SimpleNamespace(status="completed", duration_ms=100, final_response="Signed in and cancelled UnknownSaaS.", usage=None)

    class FakeLoginSDK:
        def thread_start(self, **kwargs: Any) -> FakeLoginThread:
            return FakeLoginThread()

        def close(self) -> None:
            pass

    agent = Agent(cfg, state_store=store, tools_server=tools, runtime=CodexRuntime(cfg, client=FakeLoginSDK()))  # type: ignore[arg-type]

    async def scenario() -> list[tuple[str, str]]:
        bridge = ChatBridge(cfg, agent=agent)
        sent: list[tuple[str, str]] = []
        login_url_sent = asyncio.Event()
        done_sent = asyncio.Event()

        async def send_reply(text: str, suffix: str) -> None:
            sent.append((suffix, text))
            if suffix.startswith("login_url:"):
                login_url_sent.set()
            elif suffix.startswith("reply:"):
                done_sent.set()

        await bridge.handle_message(
            space_id="spc_login",
            user_id="u1",
            platform="imessage",
            text="cancel https://unknown-saas.example/account",
            message_id="m_login_1",
            send_reply=send_reply,
        )
        await asyncio.wait_for(login_url_sent.wait(), timeout=3.0)
        # Simulate user signing in via Notte live browser and texting DONE
        fake_browser_holder[0].logged_in = True
        await bridge.handle_message(
            space_id="spc_login",
            user_id="u1",
            platform="imessage",
            text="DONE",
            message_id="m_login_2",
            send_reply=send_reply,
        )
        await asyncio.wait_for(done_sent.wait(), timeout=3.0)
        return sent

    try:
        replies = asyncio.run(scenario())
    finally:
        agent.close()
        tools.close()

    url_bubbles = [text for suffix, text in replies if suffix.startswith("login_url:")]
    assert url_bubbles == ["https://tinyurl.com/notte99"]
    assert any("Signed in and cancelled UnknownSaaS." in text for _, text in replies)
