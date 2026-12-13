"""Primitive Email client supporting both live Primitive v1 REST API and Streamable HTTP MCP.

Powers live email OTP extraction, confirmation link retrieval, and support-thread
cancellation verification. Works identically against:
  - Live Primitive Cloud API (`https://api.primitive.dev/v1` with Bearer `PRIMITIVE_API_KEY`)
  - Streamable HTTP Primitive MCP endpoint (`PRIMITIVE_MCP_URL` or `<bench_url>/primitive/mcp`)
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

import httpx

from .config import DEFAULT_PRIMITIVE_API_URL, PrimitiveConfig

OTP_PATTERNS = (
    re.compile(r"(?:code|otp|pin|verification|passcode|token)[^\d]{0,24}(\b\d{4,8}\b)", re.IGNORECASE),
    re.compile(r"\b([A-Z]{2,5}-\d{4,8})\b"),
    re.compile(r"\b(\d{6})\b"),
)
URL_PATTERN = re.compile(r"https?://[^\s<>\"'\)\]]+")


def extract_verification_hints(email_obj: dict[str, Any]) -> dict[str, Any]:
    """Extract likely OTP codes and verification/confirmation URLs from an email."""
    subject = str(email_obj.get("subject") or "")
    body_text = str(email_obj.get("body_text") or email_obj.get("text") or "")
    body_html = str(email_obj.get("body_html") or email_obj.get("html") or "")
    combined_text = f"{subject}\n{body_text}"

    codes: list[str] = []
    for pat in OTP_PATTERNS:
        for match in pat.findall(combined_text):
            code = match.strip()
            if code and code not in codes:
                codes.append(code)

    raw_links = list(email_obj.get("links") or [])
    raw_links.extend(URL_PATTERN.findall(f"{body_text} {body_html}"))
    links: list[str] = []
    for url in raw_links:
        cleaned = str(url).rstrip(".,;:")
        if cleaned and cleaned not in links:
            links.append(cleaned)

    confirm_links = [
        u
        for u in links
        if any(
            kw in u.lower()
            for kw in ("confirm", "verify", "cancel", "token", "unsubscribe", "magic", "auth")
        )
    ]

    return {
        "detected_codes": codes[:5],
        "confirmation_links": confirm_links[:5],
        "all_links": links[:10],
    }


class PrimitiveEmailClient:
    """Unified client for Primitive Email (live REST API or Streamable HTTP MCP)."""

    def __init__(
        self,
        config: PrimitiveConfig,
        *,
        http_client: httpx.Client | None = None,
        timeout: float = 25.0,
    ) -> None:
        self.config = config
        self._owns_client = http_client is None
        self._http = http_client or httpx.Client(timeout=timeout)
        self._rpc_id = 0

        # Determine active transport: MCP if explicitly set (e.g., DarkCancelBench or hosted MCP),
        # otherwise live REST API (`https://api.primitive.dev/v1`).
        if config.mode == "mcp" or (config.mode in ("auto", "bench") and config.mcp_url):
            self.transport = "mcp"
        else:
            self.transport = "rest"

    def close(self) -> None:
        if self._owns_client:
            self._http.close()

    def __enter__(self) -> PrimitiveEmailClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _auth_headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.config.api_key:
            headers["Authorization"] = f"Bearer {self.config.api_key}"
        return headers

    def _mcp_call(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if not self.config.mcp_url:
            raise RuntimeError("PRIMITIVE_MCP_URL is not configured")
        self._rpc_id += 1
        resp = self._http.post(
            self.config.mcp_url,
            headers=self._auth_headers(),
            json={
                "jsonrpc": "2.0",
                "id": self._rpc_id,
                "method": "tools/call",
                "params": {"name": tool_name, "arguments": arguments},
            },
        )
        resp.raise_for_status()
        payload = resp.json()
        if "error" in payload and payload["error"]:
            return {"error": str(payload["error"])}
        result = payload.get("result") or {}
        if result.get("isError"):
            content = result.get("content") or [{}]
            return {"error": content[0].get("text", "Primitive MCP error")}
        if isinstance(result.get("structuredContent"), dict):
            return result["structuredContent"]
        content = result.get("content") or []
        if content and isinstance(content[0], dict) and content[0].get("text"):
            return json.loads(content[0]["text"])
        return result

    def _rest_request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        base = (self.config.api_url or DEFAULT_PRIMITIVE_API_URL).rstrip("/")
        url = f"{base}/{path.lstrip('/')}"
        clean_params = {k: v for k, v in (params or {}).items() if v is not None}
        resp = self._http.request(
            method,
            url,
            headers=self._auth_headers(),
            params=clean_params or None,
            json=json_body,
        )
        resp.raise_for_status()
        raw = resp.json()
        # Live api.primitive.dev wraps responses in {"success": true, "data": ...}
        if isinstance(raw, dict) and raw.get("success") is True and "data" in raw:
            return raw["data"]
        return raw

    def resolve_sender_address(self) -> str:
        """Return configured email address or auto-discover `agent@<managed_inbox_address>`."""
        if self.config.email_address:
            return self.config.email_address
        try:
            acct = self.get_account()
            if isinstance(acct, dict):
                if acct.get("sender_address"):
                    return str(acct["sender_address"])
                managed = str(acct.get("managed_inbox_address") or "").strip()
                if managed:
                    return managed if "@" in managed else f"agent@{managed}"
        except Exception:
            pass
        return ""

    # ---- High-level email operations exposed to the agent ----

    def get_account(self) -> dict[str, Any]:
        if self.transport == "mcp":
            return self._mcp_call("getAccount", {})
        return self._rest_request("GET", "/account")

    def get_inbox_status(self) -> dict[str, Any]:
        if self.transport == "mcp":
            return self._mcp_call("getInboxStatus", {})
        return self._rest_request("GET", "/inbox/status")

    def list_emails(
        self,
        *,
        search: str | None = None,
        limit: int = 20,
        since: str | None = None,
        full: bool = False,
    ) -> dict[str, Any]:
        if self.transport == "mcp":
            args: dict[str, Any] = {"limit": limit}
            if search:
                args["search"] = search
            if since:
                args["since"] = since
            if full:
                args["full"] = True
            return self._mcp_call("listEmails", args)
        data = self._rest_request(
            "GET",
            "/emails",
            params={"limit": limit, "search": search, "since": since, "full": full or None},
        )
        if isinstance(data, list):
            return {"emails": data, "total": len(data)}
        if isinstance(data, dict) and "emails" in data:
            return data
        return {"emails": [], "total": 0}

    def search_emails(
        self,
        *,
        q: str = "",
        limit: int = 20,
        from_addr: str | None = None,
        subject: str | None = None,
    ) -> dict[str, Any]:
        if self.transport == "mcp":
            args: dict[str, Any] = {"q": q, "limit": limit}
            if from_addr:
                args["from"] = from_addr
            if subject:
                args["subject"] = subject
            return self._mcp_call("searchEmails", args)
        # Live REST fallback: query /emails with search parameter and filter locally if needed
        res = self._rest_request("GET", "/emails", params={"search": q or subject or from_addr, "limit": limit})
        emails = res if isinstance(res, list) else (res.get("emails") or res.get("data") or [])
        if from_addr or subject:
            f_from = (from_addr or "").lower()
            f_sub = (subject or "").lower()
            emails = [
                e
                for e in emails
                if (not f_from or f_from in str(e.get("from", "")).lower())
                and (not f_sub or f_sub in str(e.get("subject", "")).lower())
            ]
        return {"emails": emails[:limit], "total": len(emails[:limit])}

    def get_email(self, email_id: str) -> dict[str, Any]:
        if self.transport == "mcp":
            data = self._mcp_call("getEmail", {"id": email_id, "full": True})
        else:
            data = self._rest_request("GET", f"/emails/{email_id}")
        if isinstance(data, dict) and "error" not in data:
            data = {**data, "verification_hints": extract_verification_hints(data)}
        return data

    def send_email(
        self,
        *,
        to: str,
        subject: str,
        body_text: str,
        await_reply: bool = False,
        wait_seconds: int = 10,
        in_reply_to: str | None = None,
    ) -> dict[str, Any]:
        if self.transport == "mcp":
            args: dict[str, Any] = {
                "to": to,
                "subject": subject,
                "body_text": body_text,
                "await_reply": await_reply,
            }
            if self.config.email_address:
                args["from"] = self.config.email_address
            if in_reply_to:
                args["in_reply_to"] = in_reply_to
            res = self._mcp_call("sendEmail", args)
            if isinstance(res.get("reply"), dict):
                res["reply"]["verification_hints"] = extract_verification_hints(res["reply"])
            return res

        payload: dict[str, Any] = {
            "to": to,
            "subject": subject,
            "body_text": body_text,
        }
        sender_addr = self.resolve_sender_address()
        if sender_addr:
            payload["from"] = sender_addr
        if in_reply_to:
            payload["in_reply_to"] = in_reply_to
        if await_reply:
            payload["await_reply"] = True
            payload["wait"] = min(30, max(1, wait_seconds))
        res = self._rest_request("POST", "/send-mail", json_body=payload)
        if await_reply and not res.get("reply") and res.get("id"):
            polled = self.await_reply(str(res["id"]), wait_seconds=wait_seconds)
            if polled.get("reply"):
                res["reply"] = polled["reply"]
        return res

    def reply_to_email(
        self,
        *,
        email_id: str,
        body_text: str,
        await_reply: bool = False,
        wait_seconds: int = 10,
    ) -> dict[str, Any]:
        if self.transport == "mcp":
            args: dict[str, Any] = {
                "id": email_id,
                "body_text": body_text,
                "await_reply": await_reply,
            }
            if self.config.email_address:
                args["from"] = self.config.email_address
            res = self._mcp_call("replyToEmail", args)
            if isinstance(res.get("reply"), dict):
                res["reply"]["verification_hints"] = extract_verification_hints(res["reply"])
            return res

        # REST reply: fetch original email to preserve sender & subject
        orig = self.get_email(email_id)
        to_addr = str(orig.get("from") or orig.get("sender") or "")
        orig_subj = str(orig.get("subject") or "")
        subject = orig_subj if orig_subj.lower().startswith("re:") else f"Re: {orig_subj}"
        return self.send_email(
            to=to_addr,
            subject=subject,
            body_text=body_text,
            await_reply=await_reply,
            wait_seconds=wait_seconds,
            in_reply_to=email_id,
        )

    def await_reply(self, email_id: str, *, wait_seconds: int = 15, poll_interval: float = 2.0) -> dict[str, Any]:
        """Wait for an inbound reply in the same thread (or poll live inbox)."""
        if self.transport == "mcp":
            res = self._mcp_call("awaitReply", {"id": email_id, "wait": min(30, max(1, wait_seconds))})
            if isinstance(res.get("reply"), dict):
                res["reply"]["verification_hints"] = extract_verification_hints(res["reply"])
            return res

        deadline = time.monotonic() + max(1, min(30, wait_seconds))
        while True:
            listed = self.list_emails(limit=10)
            emails = listed.get("emails") or listed.get("data") or []
            for item in emails:
                if item.get("in_reply_to") == email_id or item.get("reply_to_id") == email_id:
                    full_msg = self.get_email(str(item["id"]))
                    return {"replied": True, "reply": full_msg}
            if time.monotonic() >= deadline:
                return {"replied": False, "reply": None}
            time.sleep(poll_interval)


PRIMITIVE_TOOLS_SPEC: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "primitive_list_emails",
            "description": "List recent emails in the user's Primitive inbox (for OTP codes, verification links, and support replies).",
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "default": 10},
                    "search": {"type": "string"},
                    "full": {"type": "boolean", "default": False},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "primitive_search_emails",
            "description": "Search Primitive emails by keyword, sender, or subject.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "limit": {"type": "integer", "default": 10},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "primitive_get_email",
            "description": "Fetch full body and extracted OTP codes / confirmation links for an email ID.",
            "parameters": {
                "type": "object",
                "properties": {"email_id": {"type": "string"}},
                "required": ["email_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "primitive_send_email",
            "description": "Send an email from the Primitive inbox (e.g. to a support cancellation address).",
            "parameters": {
                "type": "object",
                "properties": {
                    "to": {"type": "string"},
                    "subject": {"type": "string"},
                    "body_text": {"type": "string"},
                    "await_reply": {"type": "boolean", "default": False},
                },
                "required": ["to", "subject", "body_text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "primitive_reply_to_email",
            "description": "Reply to an existing email thread by email_id.",
            "parameters": {
                "type": "object",
                "properties": {
                    "email_id": {"type": "string"},
                    "body_text": {"type": "string"},
                    "await_reply": {"type": "boolean", "default": False},
                },
                "required": ["email_id", "body_text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "primitive_await_reply",
            "description": "Poll the Primitive inbox for a reply to an existing email_id.",
            "parameters": {
                "type": "object",
                "properties": {
                    "email_id": {"type": "string"},
                    "wait_seconds": {"type": "integer", "default": 15},
                },
                "required": ["email_id"],
            },
        },
    },
]
