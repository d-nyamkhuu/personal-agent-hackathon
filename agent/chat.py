"""Channel-neutral chat loop: approvals, manual logins and turns, for any chat transport."""

from __future__ import annotations

import asyncio
import logging
import re
import uuid
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from .core import Agent
from .config import AgentConfig
from .trust import parse_user_approval_reply

logger = logging.getLogger("agent.chat")

SendReplyFn = Callable[[str, str], Awaitable[None]]
"""`send_reply(text, idempotency_suffix)`: the transport delivers one message bubble."""

# Platforms that drop or reorder bubbles sent back-to-back; pause between them.
SLOW_BUBBLE_PLATFORMS = frozenset({"imessage"})


def format_approval_prompt(req: dict[str, Any]) -> str:
    site = req.get("site_id") or "subscription"
    action = req.get("action") or "Confirm charge"
    amount = float(req.get("amount_usd") or 0.0)
    reason = req.get("reason") or "Site requires confirmation."
    fee_line = f"Fee: ${amount:.2f}" if amount > 0 else "Fee: $0.00 (irreversible consequence)"
    lines = [f"Approval needed for {site}:", f"- Action: {action}", f"- {fee_line}", f"- Details: {reason}"]
    if req.get("page_warning"):
        lines.append(f"- Note: {req['page_warning']}")
    lines.append("Reply YES to approve or NO to stop.")
    return "\n".join(lines)


URL_RE = re.compile(r"https?://[^\s<>\"')]+")


def parse_manual_login_reply(text: str) -> bool | None:
    """Parse user reply while waiting for manual browser login ('DONE' -> True, 'CANCEL' -> False)."""
    cleaned = re.sub(r"[^a-z0-9\s]", " ", text.strip().lower()).strip()
    if not cleaned:
        return None
    words = cleaned.split()
    first = words[0]
    if first in ("done", "ready", "finished", "continue", "ok", "okay", "yes", "yep", "signed", "logged") or any(
        phrase in cleaned for phrase in ("i am done", "im done", "logged in", "signed in", "all set")
    ):
        return True
    if first in ("cancel", "stop", "no", "nope", "abort", "nevermind", "quit", "skip"):
        return False
    return None


def split_message_for_url_previews(text: str) -> list[str]:
    """Split a message containing URLs into prose + standalone bare URL bubbles so chat apps render link preview cards."""
    urls = URL_RE.findall(text)
    if not urls:
        return [text]
    if len(urls) == 1 and text.strip() == urls[0]:
        return [urls[0]]

    prose = URL_RE.sub("", text)
    # Clean up empty lines or dangling colons left behind after removing the URL
    clean_lines = []
    for line in prose.splitlines():
        stripped = re.sub(r"\s*:\s*$", "", line.strip())
        if stripped:
            clean_lines.append(stripped)
    bubbles: list[str] = []
    if clean_lines:
        bubbles.append("\n".join(clean_lines))
    for u in urls:
        cleaned_url = u.rstrip(".,;!?")
        if cleaned_url and cleaned_url not in bubbles:
            bubbles.append(cleaned_url)
    return bubbles or [text]


@dataclass
class PendingApproval:
    site_id: str
    amount_usd: float
    future: asyncio.Future[dict[str, Any]]


@dataclass
class PendingLogin:
    site_name: str
    future: asyncio.Future[dict[str, Any]]


class ChatBridge:
    """Channel-neutral conversation loop between a chat transport and the agent.

    A transport (Photon iMessage today) calls `handle_message` for each inbound text with a `send_reply`
    callback. The bridge resolves pending YES/NO approvals and DONE/CANCEL logins, refuses overlapping
    turns, handles `/new`, and runs the agent turn on a worker thread.
    """

    def __init__(self, config: AgentConfig, *, agent: Agent | None = None) -> None:
        self.config = config
        self.agent = agent or Agent(config)
        self.pending_approvals: dict[str, PendingApproval] = {}
        self.pending_logins: dict[str, PendingLogin] = {}
        self.active_tasks: dict[str, asyncio.Task[None]] = {}

    async def _send_with_previews(self, send_reply: SendReplyFn, text: str, suffix: str, *, platform: str) -> None:
        bubbles = split_message_for_url_previews(text)
        for idx, bubble in enumerate(bubbles):
            if idx > 0 and platform in SLOW_BUBBLE_PLATFORMS:
                await asyncio.sleep(0.35)
            key = suffix if idx == 0 else f"{suffix}:u{idx}"
            await send_reply(bubble, key)

    async def handle_message(
        self,
        *,
        space_id: str,
        user_id: str,
        platform: str,
        text: str,
        message_id: str,
        send_reply: SendReplyFn,
    ) -> None:
        cleaned = text.strip()

        # 1. If Codex is paused on a fee-approval gate in this space, resolve it immediately.
        pending = self.pending_approvals.get(space_id)
        if pending is not None and not pending.future.done():
            decision = parse_user_approval_reply(cleaned)
            if decision is None:
                await send_reply(
                    f"Still waiting on your approval for {pending.site_id} (${pending.amount_usd:.2f}). Reply YES or NO.",
                    f"clarify:{message_id}",
                )
                return
            self.pending_approvals.pop(space_id, None)
            pending.future.set_result(
                {"approved": decision, "status": "approved" if decision else "denied", "user_reply": cleaned}
            )
            ack = (
                f"Got it — approved ({pending.site_id}). Resuming now."
                if decision
                else f"Got it — denied ({pending.site_id}). Stopping now."
            )
            await send_reply(ack, f"ack:{message_id}")
            return

        # 1b. If Codex is paused waiting on manual browser login in this space, resolve it immediately.
        pending_login = self.pending_logins.get(space_id)
        if pending_login is not None and not pending_login.future.done():
            done = parse_manual_login_reply(cleaned)
            if done is None:
                await send_reply(
                    f"Still waiting for you to finish signing in to {pending_login.site_name}. Reply DONE once signed in, or CANCEL to stop.",
                    f"login_clarify:{message_id}",
                )
                return
            self.pending_logins.pop(space_id, None)
            pending_login.future.set_result(
                {"completed": done, "status": "completed" if done else "cancelled", "user_reply": cleaned}
            )
            ack = (
                f"Got it — checking {pending_login.site_name} now."
                if done
                else f"Got it — stopping {pending_login.site_name} now."
            )
            await send_reply(ack, f"login_ack:{message_id}")
            return

        # 2. Prevent overlapping turns in the same Codex thread.
        running = self.active_tasks.get(space_id)
        if running and not running.done():
            await send_reply("Still working on your previous message — give me a moment.", f"busy:{message_id}")
            return

        # 3. Allow starting a fresh Codex thread on demand.
        if cleaned.lower() in ("/new", "new chat", "reset chat"):
            self.agent.reset_thread(space_id)
            await send_reply("Started a fresh conversation thread.", f"reset:{message_id}")
            return

        # 4. Hand the raw message directly to the persistent Codex SDK thread.
        turn_id = f"turn_{uuid.uuid4().hex[:10]}"

        async def _run() -> None:
            loop = asyncio.get_running_loop()
            update_seq = 0

            def on_update(msg: str) -> None:
                nonlocal update_seq
                update_seq += 1
                asyncio.run_coroutine_threadsafe(
                    send_reply(msg, f"update:{turn_id}:{update_seq}"), loop
                ).result(timeout=20)

            async def _ask_approval(req: dict[str, Any]) -> dict[str, Any]:
                req_id = str(req.get("request_id") or uuid.uuid4().hex[:8])
                fut: asyncio.Future[dict[str, Any]] = loop.create_future()
                self.pending_approvals[space_id] = PendingApproval(
                    site_id=str(req.get("site_id") or "subscription"),
                    amount_usd=float(req.get("amount_usd") or 0.0),
                    future=fut,
                )
                await send_reply(format_approval_prompt(req), f"approval:{req_id}")
                try:
                    return await asyncio.wait_for(fut, timeout=self.config.approval_timeout_sec)
                except asyncio.TimeoutError:
                    self.pending_approvals.pop(space_id, None)
                    await send_reply("Approval timed out — stopping so no unexpected charge is made.", f"timeout:{req_id}")
                    return {"approved": False, "status": "timeout_denied", "user_reply": "Approval timed out."}

            def on_approval(req: dict[str, Any]) -> dict[str, Any]:
                return asyncio.run_coroutine_threadsafe(_ask_approval(req), loop).result(
                    timeout=self.config.approval_timeout_sec + 30
                )

            async def _ask_manual_login(req: dict[str, Any]) -> dict[str, Any]:
                req_id = str(req.get("request_id") or uuid.uuid4().hex[:8])
                site_name = str(req.get("site_name") or "this site")
                reason = str(req.get("reason") or "Sign in to your account")
                live_url = str(req.get("live_url") or "")
                fut: asyncio.Future[dict[str, Any]] = loop.create_future()
                self.pending_logins[space_id] = PendingLogin(site_name=site_name, future=fut)

                await send_reply(
                    f"Login needed for {site_name}: {reason}\n"
                    "Tap the live browser preview below to sign in securely, then reply DONE (or CANCEL to stop).",
                    f"login:{req_id}",
                )
                if live_url:
                    if platform in SLOW_BUBBLE_PLATFORMS:
                        await asyncio.sleep(0.35)
                    await send_reply(live_url, f"login_url:{req_id}")
                try:
                    return await asyncio.wait_for(fut, timeout=self.config.approval_timeout_sec)
                except asyncio.TimeoutError:
                    self.pending_logins.pop(space_id, None)
                    await send_reply(f"Login timed out for {site_name} — stopping now.", f"login_timeout:{req_id}")
                    return {"completed": False, "status": "timeout", "user_reply": "Login timed out."}

            def on_login(req: dict[str, Any]) -> dict[str, Any]:
                return asyncio.run_coroutine_threadsafe(_ask_manual_login(req), loop).result(
                    timeout=self.config.approval_timeout_sec + 30
                )

            try:
                reply = await asyncio.to_thread(
                    self.agent.handle_message,
                    space_id=space_id,
                    user_id=f"{platform}:{user_id}",
                    channel=platform,
                    text=cleaned,
                    on_approval=on_approval,
                    on_login=on_login,
                    on_update=on_update,
                )
                if reply.reply:
                    await self._send_with_previews(send_reply, reply.reply, f"reply:{turn_id}", platform=platform)
            except Exception as exc:
                logger.exception("Codex turn failed (turnId=%s)", turn_id)
                await send_reply(f"Sorry, something went wrong: {exc}", f"error:{turn_id}")
            finally:
                self.pending_approvals.pop(space_id, None)
                self.pending_logins.pop(space_id, None)
                self.active_tasks.pop(space_id, None)

        self.active_tasks[space_id] = asyncio.create_task(_run(), name=f"codex:{turn_id}")
