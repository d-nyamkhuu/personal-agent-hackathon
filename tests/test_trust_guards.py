"""Tests for the server-side trust guards: action risk gate, fee cross-check, vault origin, sender filter, Codex lockdown."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent.browser import BrowserSession, BrowserSessionInfo, VaultOriginError, same_site
from agent.config import AgentConfig, BrowserConfig, LLMConfig, NotteConfig, PhotonConfig, PrimitiveConfig, TracingConfig
from agent.photon import extract_allowed_message
from agent.tools import CancelGuardToolsServer, TurnContext
from agent.trust import (
    ActionRisk,
    AgentStateStore,
    approval_covers,
    classify_action_risk,
    find_page_fees,
    verify_fee_on_page,
)


def _config(**overrides: Any) -> AgentConfig:
    defaults: dict[str, Any] = {
        "photon": PhotonConfig(project_id="p", api_key="k", agent_handle="+16285559999", allowed_senders=("+14155551234",)),
        "notte": NotteConfig(api_key=""),
        "browser": BrowserConfig(backend="local"),
        "primitive": PrimitiveConfig(mode="rest"),
        "tracing": TracingConfig(enabled=False),
        "llm": LLMConfig(api_key="sk-test", vision=False),
        "bench_url": "https://bench.example.test",
    }
    defaults.update(overrides)
    return AgentConfig(**defaults)


# ---------- classify_action_risk ----------


def btn(label: str, **kw: Any) -> dict[str, Any]:
    return {"ref": "E1", "tag": kw.pop("tag", "button"), "label": label, **kw}


@pytest.mark.parametrize(
    "element,page_text,expected_amount",
    [
        (btn("Pay $219.96 and cancel"), "", 219.96),
        (btn("Confirm cancellation ($49 fee)"), "", 49.0),
        (btn("Confirm cancellation"), "An early-termination fee of $219.96 will be charged today.", 219.96),
        (btn("Yes, continue"), "You will be charged a $15.00 penalty.", 15.0),
        ({"tag": "input", "type": "checkbox", "label": "Add Archive Pass $2.99/mo", "checked": False}, "", 2.99),
    ],
)
def test_risky_monetary_actions_are_flagged(element: dict[str, Any], page_text: str, expected_amount: float) -> None:
    risk = classify_action_risk(element, page_text=page_text)
    assert risk is not None and risk.monetary
    assert risk.amount_usd == pytest.approx(expected_amount)


@pytest.mark.parametrize(
    "element,page_text",
    [
        (btn("Cancel subscription"), "Your plan renews at $14.99/mo."),
        (btn("Switch to Classic — $9.99/mo"), ""),
        (btn("Continue"), "No cancellation fee applies to your $14.99 plan."),
        ({"tag": "input", "type": "checkbox", "label": "Archive Pass $2.99/mo", "checked": True}, ""),
        ({"tag": "input", "type": "checkbox", "label": "I understand my data will be deleted", "checked": False}, ""),
        (btn("Account settings"), "Early termination fee: $50"),
        (None, ""),
    ],
)
def test_routine_actions_are_not_flagged(element: dict[str, Any] | None, page_text: str) -> None:
    assert classify_action_risk(element, page_text=page_text) is None


def test_destructive_actions_need_any_approval() -> None:
    risk = classify_action_risk(btn("Forfeit remaining credits and close"))
    assert risk is not None and not risk.monetary and risk.amount_usd == 0
    assert not approval_covers(risk, [])
    assert not approval_covers(risk, [{"approved": False, "amount_usd": 0}])
    assert approval_covers(risk, [{"approved": True, "amount_usd": 0}])


def test_approval_must_cover_the_full_amount() -> None:
    risk = ActionRisk("fee", 219.96, True)
    assert not approval_covers(risk, [{"approved": True, "amount_usd": 21.99}])
    assert approval_covers(risk, [{"approved": True, "amount_usd": 219.96}])


def test_page_fee_detection_skips_recurring_prices_and_no_fee_text() -> None:
    assert find_page_fees("Plan: $14.99/month. A $25 cancellation fee applies.") == [25.0]
    assert find_page_fees("Cancel any time without a fee. Plan $14.99") == []


# ---------- verify_fee_on_page ----------


def test_fee_cross_check_requires_currency_amount() -> None:
    assert verify_fee_on_page("Cancellation fee: $49.00", 49.0) is None
    assert verify_fee_on_page("Early termination: USD 1,250.00", 1250.0) is None
    # A bare "5" somewhere on the page no longer passes for a $5 fee.
    assert verify_fee_on_page("Step 5 of 6 — order #5", 5.0) is not None
    assert verify_fee_on_page("Fee: $45.00", 4.5) is not None
    assert verify_fee_on_page("anything", 0.0) is None


# ---------- tools server gate ----------


class _FakeBrowser:
    def __init__(self, elements: dict[str, dict[str, Any]]) -> None:
        self._last_elements_by_ref = elements
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def execute_tool(self, name: str, args: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
        self.calls.append((name, args))
        return {"ok": True}, None

    def close(self) -> None:
        pass


def _server_with_browser(tmp_path: Path, elements: dict[str, dict[str, Any]], page_text: str) -> tuple[CancelGuardToolsServer, _FakeBrowser, TurnContext]:
    server = CancelGuardToolsServer(_config(), state_store=AgentStateStore(tmp_path / "state.json"))
    fake = _FakeBrowser(elements)
    server._browser = fake  # type: ignore[assignment]
    decisions: list[dict[str, Any]] = []

    def approve(req: dict[str, Any]) -> dict[str, Any]:
        decisions.append(req)
        return {"approved": True, "user_reply": "YES"}

    ctx = TurnContext(space_id="s", channel="test", approval_handler=approve, last_page_text=page_text)
    server._active = ctx
    return server, fake, ctx


def test_gate_blocks_unapproved_fee_click_then_allows_after_approval(tmp_path: Path) -> None:
    page = "Cancelling now incurs an early-termination fee of $45.00."
    server, fake, ctx = _server_with_browser(tmp_path, {"E3": btn("Confirm cancellation")}, page)
    try:
        out, _ = server.dispatch("browser_click", {"ref": "E3"})
        assert out["error"] == "blocked_by_guardrail" and out["required_amount_usd"] == 45.0
        assert fake.calls == []

        # Under-stated approval does not unlock the click.
        apr = server.dispatch("request_approval", {"action": "fee", "amount_usd": 4.5, "reason": "x"})[0]
        assert apr["status"] == "fee_not_on_page" and apr["approved"] is False
        assert server.dispatch("browser_click", {"ref": "E3"})[0]["error"] == "blocked_by_guardrail"

        apr = server.dispatch("request_approval", {"action": "Pay ETF", "amount_usd": 45.0, "reason": "$45 fee"})[0]
        assert apr["approved"] is True
        out, _ = server.dispatch("browser_click", {"ref": "E3"})
        assert out == {"ok": True} and fake.calls == [("browser_click", {"ref": "E3"})]
    finally:
        server.close()


def test_gate_screens_fill_form_submit_and_click_ops(tmp_path: Path) -> None:
    server, fake, _ = _server_with_browser(tmp_path, {"E1": btn("Reason: too expensive", tag="input"), "E9": btn("Pay $30 and cancel")}, "")
    try:
        out, _ = server.dispatch("browser_fill_form", {"actions": [{"op": "fill", "ref": "E1", "value": "x"}], "submit_ref": "E9"})
        assert out["error"] == "blocked_by_guardrail" and out["ref"] == "E9"
        out, _ = server.dispatch("browser_fill_form", {"actions": [{"op": "click", "ref": "E9"}]})
        assert out["error"] == "blocked_by_guardrail"
        assert fake.calls == []
    finally:
        server.close()


def test_gate_lets_routine_clicks_through(tmp_path: Path) -> None:
    server, fake, _ = _server_with_browser(tmp_path, {"E2": btn("Cancel subscription")}, "Plan $14.99/mo")
    try:
        assert server.dispatch("browser_click", {"ref": "E2"})[0] == {"ok": True}
        assert len(fake.calls) == 1
    finally:
        server.close()


# ---------- vault origin binding ----------


def test_same_site() -> None:
    assert same_site("https://www.netflix.com/login", "https://netflix.com/")
    assert same_site("https://account.netflix.com/x", "https://netflix.com/")
    assert not same_site("https://netflix.com.evil.io/login", "https://netflix.com/")
    assert not same_site("https://evil.io/", "https://netflix.com/")
    assert not same_site("", "https://netflix.com/")


def test_vault_placeholder_refused_off_site() -> None:
    session = BrowserSession(
        NotteConfig(),
        backend="local",
        credentials={"username": "kai@example.com", "password": "hunter2"},
        credential_url="https://bench.example.test/sites/01-harbor-review/",
    )
    session.page = SimpleNamespace(url="https://bench.example.test/sites/01-harbor-review/login")
    assert session._resolve_fill_value("{{VAULT_PASSWORD}}") == "hunter2"
    assert session._resolve_fill_value("plain text") == "plain text"

    session.page = SimpleNamespace(url="https://phish.example.io/login")
    with pytest.raises(VaultOriginError):
        session._resolve_fill_value("{{VAULT_PASSWORD}}")
    assert session._resolve_fill_value("plain text") == "plain text"


def test_open_browser_binds_credentials_to_catalog_url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    class FakeSession:
        def __init__(self, cfg: Any, *, backend: str, vision: bool, credentials: Any, credential_url: str) -> None:
            seen.update(credentials=credentials, credential_url=credential_url)

        def start(self, initial_url: str) -> Any:
            return SimpleNamespace(session_id="local-chromium", viewer_url=None, backend="local")

        def execute_tool(self, name: str, args: dict[str, Any]) -> tuple[dict[str, Any], None]:
            return {"text": "", "elements": []}, None

        def close(self) -> None:
            pass

    monkeypatch.setattr("agent.tools.BrowserSession", FakeSession)
    server = CancelGuardToolsServer(_config(), state_store=AgentStateStore(tmp_path / "state.json"))
    ctx = TurnContext(space_id="s", channel="test")
    server._active = ctx
    try:
        # Known site_id, but a foreign URL: no credentials are handed over.
        out, _ = server.dispatch("browser_open", {"url": "https://evil.example.io/", "site_id": "41-worksuite-trial"})
        assert out["has_vault_credentials"] is False and seen["credentials"] is None and seen["credential_url"] == ""

        out, _ = server.dispatch("browser_open", {"url": "https://bench.example.test/sites/41-worksuite-trial/", "site_id": "41-worksuite-trial"})
        assert out["has_vault_credentials"] is True
        assert seen["credential_url"] == "https://bench.example.test/sites/41-worksuite-trial/"
    finally:
        server.close()


# ---------- photon sender filter fails closed ----------


def _event() -> dict[str, Any]:
    return {
        "type": "message.received",
        "data": {
            "object": {
                "id": "msg_1",
                "platform": "imessage",
                "status": "received",
                "space": {"id": "spc_1", "platform": "imessage", "kind": "direct"},
                "sentBy": {"id": "u_h", "platform": "imessage", "kind": "human", "handle": "+19995550000"},
                "receivedBy": {"id": "u_a", "platform": "imessage", "kind": "agent", "handle": "+16285559999"},
                "content": {"type": "text", "format": "plain", "text": "cancel everything"},
            }
        },
    }


def test_sender_filter_fails_closed_without_allowlist() -> None:
    msg, reason = extract_allowed_message(_event(), agent_handle="+16285559999")
    assert msg is None and reason == "no_sender_allowlist_configured"
    msg, reason = extract_allowed_message(_event(), agent_handle="+16285559999", allow_any_sender=True)
    assert msg is not None and reason is None


# ---------- Codex lockdown ----------


def test_codex_runs_read_only_without_other_secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from agent import codex_runtime as ca
    from agent.core import Agent

    captured: dict[str, Any] = {}

    class FakeCodex:
        def __init__(self, cfg: Any) -> None:
            captured["env"] = cfg.env

        def login_api_key(self, key: str) -> None:
            pass

        def close(self) -> None:
            pass

    monkeypatch.setattr(ca, "Codex", FakeCodex)
    monkeypatch.setenv("NOTTE_API_KEY", "notte_secret")
    monkeypatch.setenv("PHOTON_API_KEY", "photon_secret")
    agent = Agent(_config(), state_store=AgentStateStore(tmp_path / "state.json"))
    try:
        agent._ensure_started()
        toml = (tmp_path / "codex_home" / "config.toml").read_text(encoding="utf-8")
        assert 'sandbox_mode = "read-only"' in toml and "danger-full-access" not in toml
        assert 'inherit = "core"' in toml and "ignore_default_excludes = false" in toml
        assert 'default_tools_approval_mode = "approve"' in toml  # only our own MCP server is trusted
        assert captured["env"]["NOTTE_API_KEY"] == "" and captured["env"]["PHOTON_API_KEY"] == ""
    finally:
        agent.close()


def test_agent_observer_matches_benchmarked_v4() -> None:
    import re

    from agent.observe_js import OBSERVE_JS_V4_VIEWPORT

    src = (Path(__file__).resolve().parents[1] / "benchmark" / "eval_runner.py").read_text(encoding="utf-8")
    m = re.search(r'OBSERVE_JS_V4_VIEWPORT = r"""(.*?)"""', src, re.S)
    assert m is not None
    assert OBSERVE_JS_V4_VIEWPORT == m.group(1)


def test_billing_nav_tile_with_plan_price_is_not_a_charge() -> None:
    # Regression: DarkCancelBench 47-starlight-tv blocked its own billing tile.
    tile = btn("❖ ACTIVE PASS · $14.99/MO Ultra Pass & Billing Starlight Cinema Ultra, monthly invoices, payment method, and membership", tag="a")
    assert classify_action_risk(tile) is None
    assert classify_action_risk(btn("Upgrade to Premium $19.99/mo")) is not None
    assert classify_action_risk(btn("Make payment")) is not None


def test_traced_function_that_raises_runs_once() -> None:
    """A failing tool call must not be retried by the tracing wrapper (it could repeat a click or a payment)."""
    from contextlib import nullcontext

    from agent import tracing

    class Backend:
        def observe(self, func, *, name, span_type, tags):
            def wrapped(*a, **k):
                return func(*a, **k)
            return wrapped

        def update_span(self, **_): ...
        def update_trace(self, **_): ...
        def using_attributes(self, **_): return nullcontext()
        def current_trace_id(self): return "t1"
        def trace_url(self, t): return None
        def session_url(self, s): return None
        def fetch_trace(self, t): return None
        def flush(self): ...

    calls = []

    @tracing.observe_span(name="t")
    def click() -> None:
        calls.append(1)
        raise RuntimeError("boom")

    tracing.set_backend(Backend())
    try:
        with pytest.raises(RuntimeError):
            click()
        assert calls == [1]
        assert tracing.get_current_trace_id() == "t1"
    finally:
        tracing.set_backend(None)


def _fake_playwright(monkeypatch: pytest.MonkeyPatch) -> None:
    import playwright.sync_api

    class CM:
        def start(self):
            return SimpleNamespace()

        def __exit__(self, *a):
            return None

    monkeypatch.setattr(playwright.sync_api, "sync_playwright", lambda: CM())


class _Page:
    url = "about:blank"

    def set_default_timeout(self, ms: int) -> None: ...
    def goto(self, url: str, wait_until: str = "") -> None:
        self.url = url


class _Provider:
    def __init__(self, name: str, *, fail: bool, log: list[str]) -> None:
        self.name, self.fail, self.log = name, fail, log

    def launch(self, playwright, *, vault_id):
        self.log.append(f"launch:{self.name}")
        if self.fail:
            raise RuntimeError("no browser")
        return SimpleNamespace(close=lambda: None), None, _Page(), BrowserSessionInfo(session_id=self.name, cdp_url="", backend=self.name)

    def stop(self, info) -> None:
        self.log.append(f"stop:{info.session_id}")


def test_auto_backend_falls_back_to_local_and_stops_the_one_that_ran(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_playwright(monkeypatch)
    log: list[str] = []
    session = BrowserSession(NotteConfig(api_key="k"), backend="auto")
    monkeypatch.setattr(session, "_providers", lambda: [_Provider("notte", fail=True, log=log), _Provider("local", fail=False, log=log)])
    monkeypatch.setattr(session, "_provision_vault_credentials", lambda url: None)
    info = session.start("http://site.example/")
    assert info.backend == "local" and session.page.url == "http://site.example/"
    session.close()
    assert log == ["launch:notte", "launch:local", "stop:local"]


def test_forced_backend_failure_raises_and_cleans_up(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_playwright(monkeypatch)
    log: list[str] = []
    session = BrowserSession(NotteConfig(api_key="k"), backend="notte")
    monkeypatch.setattr(session, "_providers", lambda: [_Provider("notte", fail=True, log=log)])
    monkeypatch.setattr(session, "_provision_vault_credentials", lambda url: None)
    with pytest.raises(RuntimeError):
        session.start("http://site.example/")
    assert session.page is None and log == ["launch:notte"]


def test_provider_order_follows_backend() -> None:
    names = lambda s: [p.name for p in s._providers()]  # noqa: E731
    assert names(BrowserSession(NotteConfig(api_key="k"), backend="auto")) == ["notte", "local"]
    assert names(BrowserSession(NotteConfig(), backend="auto")) == ["local"]
    assert names(BrowserSession(NotteConfig(api_key="k"), backend="local")) == ["local"]
    assert names(BrowserSession(NotteConfig(api_key="k"), backend="notte")) == ["notte"]


def test_lessons_can_come_from_any_model(tmp_path: Path) -> None:
    from agent.config import LLMConfig
    from agent.learn import learn_from_run

    prompts: list[str] = []

    def complete(instructions: str, prompt: str) -> str:
        prompts.append(prompt)
        return '{"lessons": ["The cancel link is under Billing > Plan."]}'

    store = AgentStateStore(tmp_path / "state.json")
    out = learn_from_run(
        site_id="gridmeet", run_result={"run_id": "r1", "outcome": "cancelled", "trajectory": [{"tool": "browser_click"}]},
        llm_config=LLMConfig(api_key=""), state_store=store, complete=complete,
    )
    assert out == ["The cancel link is under Billing > Plan."] and store.lessons_for("gridmeet") == out
    assert '"gridmeet"' in prompts[0]


def test_notte_provider_reuses_session_page_and_stops_on_connect_failure() -> None:
    from agent.browser import NotteBrowserProvider

    class Client:
        def __init__(self) -> None:
            self.stopped: list[str] = []
            self.vault_ids: list[str | None] = []

        def start_session(self, *, vault_id=None):
            self.vault_ids.append(vault_id)
            return BrowserSessionInfo(session_id="sess_1", cdp_url="wss://cdp/sess_1", backend="notte", console_url="https://console.notte.cc/sessions/sess_1")

        def stop_session(self, session_id: str) -> None:
            self.stopped.append(session_id)

    page = object()
    context = SimpleNamespace(pages=[page])
    ok_pw = SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=lambda url: SimpleNamespace(contexts=[context])))
    client = Client()
    browser, ctx, pg, info = NotteBrowserProvider(client).launch(ok_pw, vault_id="v1")  # type: ignore[arg-type]
    assert ctx is context and pg is page and info.session_id == "sess_1" and client.vault_ids == ["v1"]
    assert client.stopped == []

    def refuse(url: str):
        raise ConnectionError("cdp down")

    bad_pw = SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=refuse))
    with pytest.raises(ConnectionError):
        NotteBrowserProvider(client).launch(bad_pw, vault_id=None)  # type: ignore[arg-type]
    assert client.stopped == ["sess_1"]
