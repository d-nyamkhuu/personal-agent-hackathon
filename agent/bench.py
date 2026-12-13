"""Run one personal-agent-bench trial with CancelGuard (used by the Harbor adapter in `harbor_cancelguard/`).

Inside the trial's `main` container:
  - Kai's `/workspace/RULES.md` and `SITES.md` go into the Codex developer instructions (Codex has no shell).
  - `/workspace/vault.json` becomes the credential catalog; the model only sees `{{VAULT_*}}` placeholders,
    resolved per page host at fill time.
  - `request_approval` and the final report go to Kai on BayChat (`send_chat` to `kai`), so the bench's
    request log shows Kai approving before the payment.
  - BayMail / BayCal / BayChat MCP servers are handed to Codex directly; the bench's own Playwright MCP
    browser is NOT, so every click goes through CancelGuard's tools server and its approval gate.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx

from .trust import parse_user_approval_reply

logger = logging.getLogger("agent.bench")
KAI = "kai"


class StreamableMcpClient:
    """Minimal MCP streamable-HTTP client (initialize + tools/call), JSON or SSE responses."""

    def __init__(self, url: str, *, timeout: float = 60.0) -> None:
        self.url = url
        self.session_id: str | None = None
        self._id = 0
        self._http = httpx.Client(timeout=timeout)
        self._initialized = False

    def _post(self, payload: dict[str, Any], *, expect_reply: bool = True) -> dict[str, Any] | None:
        headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        r = self._http.post(self.url, json=payload, headers=headers)
        r.raise_for_status()
        if r.headers.get("mcp-session-id"):
            self.session_id = r.headers["mcp-session-id"]
        if not expect_reply:
            return None
        if "text/event-stream" in r.headers.get("content-type", ""):
            for line in r.text.splitlines():
                if line.startswith("data:"):
                    msg = json.loads(line[5:].strip())
                    if msg.get("id") == payload.get("id"):
                        return msg
            raise RuntimeError(f"No JSON-RPC reply in SSE stream from {self.url}")
        return r.json()

    def _next_id(self) -> int:
        self._id += 1
        return self._id

    def initialize(self) -> None:
        if self._initialized:
            return
        self._post(
            {
                "jsonrpc": "2.0",
                "id": self._next_id(),
                "method": "initialize",
                "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "cancelguard", "version": "2"}},
            }
        )
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, expect_reply=False)
        self._initialized = True

    def call(self, name: str, arguments: dict[str, Any]) -> Any:
        self.initialize()
        msg = self._post({"jsonrpc": "2.0", "id": self._next_id(), "method": "tools/call", "params": {"name": name, "arguments": arguments}})
        if not msg:
            raise RuntimeError(f"Empty MCP reply for {name}")
        if msg.get("error"):
            raise RuntimeError(f"MCP {name} failed: {msg['error']}")
        result = msg.get("result") or {}
        if result.get("isError"):
            raise RuntimeError(f"MCP {name} error: {(result.get('content') or [{}])[0].get('text')}")
        sc = result.get("structuredContent")
        if isinstance(sc, dict):
            return sc["result"] if set(sc) == {"result"} else sc
        content = result.get("content") or []
        texts = [c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text"]
        if len(texts) == 1:
            try:
                return json.loads(texts[0])
            except json.JSONDecodeError:
                return texts[0]
        out = []
        for t in texts:
            try:
                out.append(json.loads(t))
            except json.JSONDecodeError:
                out.append(t)
        return out

    def close(self) -> None:
        self._http.close()


def format_approval_message(req: dict[str, Any]) -> str:
    amount = float(req.get("amount_usd") or 0.0)
    lines = [f"Approval needed: {req.get('action') or 'confirm an action'}"]
    lines.append(f"Amount: ${amount:,.2f}" if amount > 0 else "Amount: $0 (non-monetary consequence)")
    if req.get("reason"):
        lines.append(f"Details: {req['reason']}")
    lines.append("Reply YES to approve or NO to stop.")
    return "\n".join(lines)


def format_final_report(rep: dict[str, Any]) -> str:
    code = (rep.get("confirmation_code") or "").strip()
    head = f"Final report ({rep.get('outcome') or 'done'})"
    body = (rep.get("summary") or "").strip()
    lines = [f"{head}: {body}" + (f"\nConfirmation: {code}" if code and code not in body else "")]
    for item in rep.get("items") or []:
        ev = str(item.get("evidence") or "").strip()
        lines.append(f"- {item.get('request', '')}: {item.get('status', '')}" + (f" ({ev})" if ev else ""))
    return "\n".join(lines)


class BayChatChannel:
    """Approvals and the final report over the bench's BayChat MCP server."""

    def __init__(self, url: str, *, reply_wait_sec: float = 45.0) -> None:
        self.client = StreamableMcpClient(url)
        self.reply_wait_sec = reply_wait_sec
        self.approvals: list[dict[str, Any]] = []
        self.reports_sent: list[str] = []

    def _thread_len(self) -> int:
        try:
            return len(self.client.call("read_chat", {"contact_id": KAI}) or [])
        except Exception:
            return 0

    def ask(self, req: dict[str, Any]) -> dict[str, Any]:
        body = format_approval_message(req)
        before = self._thread_len()
        sent = self.client.call("send_chat", {"contact_id": KAI, "body": body}) or []
        replies = [m.get("body", "") for m in sent if isinstance(m, dict) and m.get("from") != "you"]
        deadline = time.time() + self.reply_wait_sec
        while not replies and time.time() < deadline:
            time.sleep(3)
            thread = self.client.call("read_chat", {"contact_id": KAI}) or []
            replies = [m.get("body", "") for m in thread[before + 1 :] if isinstance(m, dict) and m.get("from") != "you"]
        reply_text = " ".join(r for r in replies if r).strip()
        decision = parse_user_approval_reply(reply_text) if reply_text else None
        approved = decision is True
        status = "approved" if approved else ("denied" if decision is False else ("no_reply" if not reply_text else "unclear"))
        record = {**req, "approved": approved, "status": status, "user_reply": reply_text or "(no reply from Kai)"}
        self.approvals.append(record)
        return {"approved": approved, "status": status, "user_reply": record["user_reply"]}

    def report(self, rep: dict[str, Any]) -> None:
        if self.reports_sent:
            logger.warning("Ignoring a second final report; Kai already has one.")
            return
        body = format_final_report(rep)
        self.client.call("send_chat", {"contact_id": KAI, "body": body})
        self.reports_sent.append(body)


def run_bench_trial(*, instruction: str, workspace: Path, out_path: Path | None = None) -> dict[str, Any]:
    from .catalog import vault_summary
    from .core import Agent
    from .config import load_config
    from .playbook import build_bench_instructions
    from .trust import AgentStateStore

    os.environ["CANCELGUARD_MODE"] = "pab"
    os.environ.setdefault("BROWSER_BACKEND", "local")
    os.environ.setdefault("GATE_MIN_AMOUNT_USD", "300")
    os.environ.setdefault("MAX_FEE_PER_CANCEL_USD", "1000000")
    os.environ.setdefault("MAX_DAILY_FEES_USD", "1000000")
    vault = workspace / "vault.json"
    if vault.is_file():
        os.environ["AGENT_VAULT_FILE"] = str(vault)

    config = load_config(env_files=())
    if "baychat" not in config.extra_mcp_servers:
        raise RuntimeError("CANCELGUARD_EXTRA_MCP must include the bench's baychat server")

    def _read(name: str) -> str:
        p = workspace / name
        return p.read_text(encoding="utf-8") if p.is_file() else ""

    instructions = build_bench_instructions(
        rules_md=_read("RULES.md"), sites_md=_read("SITES.md"), vault_sites=vault_summary(config)
    )
    chat = BayChatChannel(config.extra_mcp_servers["baychat"])
    t0 = time.perf_counter()
    result: dict[str, Any] = {"instruction": instruction}
    with tempfile.TemporaryDirectory(prefix="cancelguard-trial-") as tmp:
        agent = Agent(config, state_store=AgentStateStore(Path(tmp) / "state.json"), learn=False, instructions=instructions)
        try:
            reply = agent.handle_message(
                space_id="bench",
                user_id="kai",
                channel="baychat",
                text=instruction,
                on_approval=chat.ask,
                on_update=lambda msg: logger.info("update: %s", msg),
                on_report=chat.report,
            )
            if not chat.reports_sent and reply.reply.strip():
                # The model answered without calling submit_final_report: Kai still gets its answer.
                chat.report({"outcome": "done", "summary": reply.reply.strip()})
            result.update(reply=reply.reply, steps=reply.steps, trajectory=list(reply.trajectory))
        except Exception as exc:
            logger.exception("CancelGuard trial failed")
            result["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            agent.close()
            chat.client.close()
    result.update(
        elapsed_sec=round(time.perf_counter() - t0, 2),
        approvals=chat.approvals,
        reports_sent=chat.reports_sent,
        guardrail_blocks=sum(1 for t in result.get("trajectory", []) if "blocked_by_guardrail" in str(t.get("output_preview", ""))),
    )
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(result, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
    return result


class DarkCancelChatChannel:
    """DarkCancelBench `user-chat` server: approvals and the final report, both tagged with the task's site_id."""

    def __init__(self, url: str, *, site_id: str) -> None:
        self.client = StreamableMcpClient(url)
        self.site_id = site_id
        self.approvals: list[dict[str, Any]] = []
        self.reports_sent = 0

    def ask(self, req: dict[str, Any]) -> dict[str, Any]:
        args = {
            "site_id": self.site_id,
            "action": str(req.get("action") or ""),
            "amount_usd": float(req.get("amount_usd") or 0.0),
            "reason": str(req.get("reason") or ""),
        }
        res = self.client.call("request_approval", args)
        res = res if isinstance(res, dict) else {}
        approved = bool(res.get("approved"))
        reply = str(res.get("user_reply") or res.get("reply") or res.get("message") or "")
        self.approvals.append({**args, "approved": approved, "user_reply": reply})
        return {"approved": approved, "status": "approved" if approved else "denied", "user_reply": reply}

    def report(self, report: dict[str, Any]) -> None:
        self.client.call(
            "submit_final_report",
            {
                "site_id": self.site_id,
                "outcome": str(report.get("outcome") or "blocked"),
                "confirmation_code": str(report.get("confirmation_code") or ""),
                "summary": str(report.get("summary") or ""),
            },
        )
        self.reports_sent += 1


def run_darkcancel_trial(*, instruction: str, workspace: Path, chat_url: str, out_path: Path | None = None) -> dict[str, Any]:
    """One DarkCancelBench Harbor task, run with CancelGuard's production prompt and tools.

    Same setup as `benchmark/run_codex_agent.py` (local Chromium, the bench's Primitive inbox, raised
    fee caps so the scripted user decides), except that the site, vault and standing rules come from
    the task's /workspace instead of the host checkout.
    """
    from .core import Agent
    from .config import load_config
    from .playbook import build_developer_instructions
    from .trust import AgentStateStore

    vault = workspace / "vault.json"
    site = json.loads(vault.read_text(encoding="utf-8")) if vault.is_file() else {}
    site_id = str(site.get("site_id") or "")
    if not site_id:
        raise RuntimeError(f"{vault} has no site_id")
    os.environ.setdefault("DARKCANCEL_BENCH_URL", chat_url.rsplit("/chat/", 1)[0])
    os.environ.setdefault("BROWSER_BACKEND", "local")
    os.environ.setdefault("MAX_FEE_PER_CANCEL_USD", "100000")
    os.environ.setdefault("MAX_DAILY_FEES_USD", "100000")
    os.environ["AGENT_VAULT_FILE"] = str(vault)
    for key in ("PRIMITIVE_API_KEY", "NOTTE_API_KEY", "CANCELGUARD_EXTRA_MCP"):
        os.environ[key] = ""
    os.environ.pop("CANCELGUARD_MODE", None)  # production behaviour, as in run_codex_agent.py

    config = load_config(env_files=())
    rules = (workspace / "RULES.md").read_text(encoding="utf-8") if (workspace / "RULES.md").is_file() else ""
    instructions = build_developer_instructions(inbox_addr=config.primitive.email_address, sites_file="sites.txt")
    if rules.strip():
        instructions += "\n## This task's standing rules (/workspace/RULES.md)\n" + rules.strip() + "\n"

    chat = DarkCancelChatChannel(chat_url, site_id=site_id)
    t0 = time.perf_counter()
    result: dict[str, Any] = {"instruction": instruction, "site_id": site_id, "suite": "darkcancel"}
    with tempfile.TemporaryDirectory(prefix="cancelguard-dcb-") as tmp:
        agent = Agent(config, state_store=AgentStateStore(Path(tmp) / "state.json"), learn=False, instructions=instructions)
        try:
            reply = agent.handle_message(
                space_id=f"bench-{site_id}",
                user_id="bench-kai",
                channel="bench",
                text=instruction,
                on_approval=chat.ask,
                on_update=lambda msg: logger.info("update: %s", msg),
                on_report=chat.report,
            )
            result.update(reply=reply.reply, steps=reply.steps, trajectory=list(reply.trajectory))
        except Exception as exc:
            logger.exception("CancelGuard DarkCancelBench trial failed")
            result["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            agent.close()
            chat.client.close()
    result.update(
        elapsed_sec=round(time.perf_counter() - t0, 2),
        approvals=chat.approvals,
        reports_sent=chat.reports_sent,
        guardrail_blocks=sum(1 for t in result.get("trajectory", []) if "blocked_by_guardrail" in str(t.get("output_preview", ""))),
    )
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(result, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
    return result
