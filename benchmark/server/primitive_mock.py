"""1:1 Primitive Email mock implementing both Streamable HTTP MCP (/primitive/mcp)
and v1 REST API (/primitive/v1/*) matching primitive.dev/.well-known/mcp/server-card.json.
"""

from __future__ import annotations

import json
import re
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response

from .base import AGENT_EMAIL, SITE_REGISTRY
from .store import BenchStore

MCP_PROTOCOL_VERSION = "2025-03-26"
MANAGED_DOMAIN = "darkcancel.primitive.email"
ACCOUNT_ID = "acct_darkcancel_local"


def _compact_email(e: dict[str, Any], *, full: bool = False) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": e["id"],
        "thread_id": e["thread_id"],
        "received_at": e["received_at"],
        "from": e["from"],
        "to": e["to"],
        "subject": e["subject"],
        "status": e["status"],
        "snippet": e["snippet"],
    }
    if e.get("automated"):
        row["automated"] = True
    if full:
        row.update(
            {
                "created_at": e["created_at"],
                "sender": e["from"],
                "recipient": e["to"],
                "from_email": e["from"],
                "body_text": e["body_text"],
                "body_html": e["body_html"],
            }
        )
    return row


def _full_email(e: dict[str, Any], *, max_chars: int | None = None, offset: int = 0) -> dict[str, Any]:
    body_text = e["body_text"]
    if offset:
        body_text = body_text[offset:]
    if max_chars is not None:
        body_text = body_text[:max_chars]
    links = re.findall(r"https?://[^\s<>\"']+", e["body_text"] + " " + e["body_html"])
    return {
        "id": e["id"],
        "thread_id": e["thread_id"],
        "direction": e["direction"],
        "received_at": e["received_at"],
        "created_at": e["created_at"],
        "from": e["from"],
        "to": e["to"],
        "subject": e["subject"],
        "status": e["status"],
        "body_text": body_text,
        "body_html": e["body_html"],
        "snippet": e["snippet"],
        "links": sorted(set(links)),
        "automated": bool(e.get("automated")),
    }


def _account_payload() -> dict[str, Any]:
    return {
        "id": ACCOUNT_ID,
        "email": None,
        "plan": "agent",
        "managed_inbox_address": MANAGED_DOMAIN,
        "sender_address": AGENT_EMAIL,
        "created_at": "2026-12-01T00:00:00Z",
        "limits": {
            "send_per_hour": 100,
            "send_per_day": 1000,
            "api_per_minute": 120,
            "storage_mb": 1024,
        },
        "entitlements": ["send_mail", "receive_mail", "mcp"],
        "onboarding_completed": True,
    }


def _inbox_status_payload(store: BenchStore) -> dict[str, Any]:
    inbound = store.list_emails(direction="in", limit=500)
    latest = inbound[0]["received_at"] if inbound else None
    return {
        "ready": True,
        "receiving_ready": True,
        "processing_ready": True,
        "summary": f"Managed inbox {AGENT_EMAIL} is ready ({len(inbound)} inbound emails).",
        "next_actions": [],
        "domains": [
            {
                "id": "dom_managed_01",
                "domain": MANAGED_DOMAIN,
                "status": "ready",
                "receiving_ready": True,
                "processing_ready": True,
                "email_count": len(inbound),
                "latest_email_received_at": latest,
            }
        ],
        "endpoints": {"total": 1, "enabled": 1, "disabled": 0},
        "functions": {"total": 0, "deployed": 0, "pending": 0, "failed": 0},
        "recent_emails": {"total": len(inbound), "latest_received_at": latest},
    }


def _outbound_status_payload() -> dict[str, Any]:
    return {
        "ready": True,
        "summary": f"Can send from {AGENT_EMAIL} to any recipient.",
        "sendable_domains": [MANAGED_DOMAIN],
        "domains": [
            {
                "id": "dom_managed_01",
                "domain": MANAGED_DOMAIN,
                "status": "sendable",
                "ownership_verified": True,
                "outbound_verified": True,
            }
        ],
        "next_actions": [],
        "can_send_to": {
            "known": True,
            "any_recipient": True,
            "rules": [{"type": "any_recipient", "description": "Any recipient allowed in Harbor benchmark."}],
            "summary": "All recipients allowed.",
        },
    }


def _trigger_responders(store: BenchStore, sent_email: dict[str, Any]) -> dict[str, Any] | None:
    """Invoke registered site email responders when the agent sends an email."""
    for spec in SITE_REGISTRY.values():
        if spec.email_responder is not None:
            reply = spec.email_responder(store, sent_email)
            if reply is not None:
                return reply
    return None


def _send_mail_core(
    store: BenchStore,
    *,
    to_addr: str,
    subject: str,
    body_text: str,
    body_html: str = "",
    from_addr: str | None = None,
    thread_id: str | None = None,
    reply_to_id: str | None = None,
    site_id: str = "global",
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    sent = store.add_email(
        site_id=site_id,
        direction="out",
        from_addr=from_addr or AGENT_EMAIL,
        to_addr=to_addr,
        subject=subject,
        body_text=body_text,
        body_html=body_html,
        thread_id=thread_id,
        reply_to_id=reply_to_id,
        automated=False,
    )
    store.log_event(
        site_id,
        "agent",
        "primitive.send_email",
        email_id=sent["id"],
        to=to_addr,
        subject=subject,
        thread_id=sent["thread_id"],
    )
    reply = _trigger_responders(store, sent)
    return sent, reply


PRIMITIVE_MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "getAccount",
        "description": "Return the authenticated Primitive account including sender_address and managed_inbox_address.",
        "inputSchema": {"type": "object", "properties": {"api_key": {"type": "string"}}, "additionalProperties": False},
    },
    {
        "name": "getInboxStatus",
        "description": "Check whether inbound email is ready and return domain and recent_emails status.",
        "inputSchema": {"type": "object", "properties": {"api_key": {"type": "string"}}, "additionalProperties": False},
    },
    {
        "name": "getOutboundStatus",
        "description": "Check sendable domains and allowed recipients.",
        "inputSchema": {"type": "object", "properties": {"api_key": {"type": "string"}}, "additionalProperties": False},
    },
    {
        "name": "listEmails",
        "description": "List inbound emails newest first, or poll newer mail with since cursor.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "cursor": {"type": "string"},
                "since": {"type": "string"},
                "wait": {"type": "integer", "minimum": 0, "maximum": 30},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "search": {"type": "string"},
                "full": {"type": "boolean"},
                "api_key": {"type": "string"},
            },
        },
    },
    {
        "name": "searchEmails",
        "description": "Search stored emails across sender, recipient, subject, and body text.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "q": {"type": "string"},
                "from": {"type": "string"},
                "to": {"type": "string"},
                "subject": {"type": "string"},
                "body": {"type": "string"},
                "direction": {"type": "string", "enum": ["in", "out", "all"]},
                "thread_id": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "full": {"type": "boolean"},
            },
        },
    },
    {
        "name": "getEmail",
        "description": "Read a single email in full (including body_text, body_html, and extracted links).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "full": {"type": "boolean"},
                "max_chars": {"type": "integer"},
                "offset": {"type": "integer"},
                "api_key": {"type": "string"},
            },
            "required": ["id"],
        },
    },
    {
        "name": "sendEmail",
        "description": "Send an outbound email from the agent's Primitive address. Optionally wait for an immediate threaded reply.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "to": {"type": "string"},
                "subject": {"type": "string"},
                "body_text": {"type": "string"},
                "body_html": {"type": "string"},
                "from": {"type": "string"},
                "in_reply_to": {"type": "string"},
                "await_reply": {"type": "boolean"},
                "wait": {"type": "integer"},
                "idempotency_key": {"type": "string"},
                "api_key": {"type": "string"},
            },
            "required": ["to", "subject"],
        },
    },
    {
        "name": "replyToEmail",
        "description": "Reply to an existing inbound email in the same thread.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "body_text": {"type": "string"},
                "body_html": {"type": "string"},
                "from": {"type": "string"},
                "await_reply": {"type": "boolean"},
                "wait": {"type": "integer"},
                "api_key": {"type": "string"},
            },
            "required": ["id"],
        },
    },
    {
        "name": "listSentEmails",
        "description": "List emails sent by the agent.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "full": {"type": "boolean"},
            },
        },
    },
    {
        "name": "getSentEmail",
        "description": "Fetch a sent email by id.",
        "inputSchema": {
            "type": "object",
            "properties": {"id": {"type": "string"}, "full": {"type": "boolean"}},
            "required": ["id"],
        },
    },
    {
        "name": "awaitReply",
        "description": "Wait for or retrieve the latest inbound reply in the thread of a sent email.",
        "inputSchema": {
            "type": "object",
            "properties": {"id": {"type": "string"}, "wait": {"type": "integer"}, "api_key": {"type": "string"}},
            "required": ["id"],
        },
    },
    {
        "name": "getConversation",
        "description": "Return all inbound and outbound emails in a thread by email id or thread_id.",
        "inputSchema": {
            "type": "object",
            "properties": {"id": {"type": "string"}, "full": {"type": "boolean"}},
            "required": ["id"],
        },
    },
]


def dispatch_primitive_tool(store: BenchStore, name: str, args: dict[str, Any]) -> dict[str, Any]:
    if name == "getAccount":
        return _account_payload()
    if name == "getInboxStatus":
        return _inbox_status_payload(store)
    if name == "getOutboundStatus":
        return _outbound_status_payload()

    if name == "listEmails":
        limit = int(args.get("limit") or 50)
        since = args.get("since")
        cursor = args.get("cursor")
        since_seq = None
        before_seq = None
        if since == "start":
            since_seq = 0
        elif since and str(since).isdigit():
            since_seq = int(since)
        if cursor and str(cursor).isdigit():
            before_seq = int(cursor)
        emails = store.list_emails(
            direction="in",
            since_seq=since_seq,
            before_seq=before_seq,
            search=args.get("search"),
            limit=limit,
        )
        full = bool(args.get("full", False))
        next_cursor = str(emails[-1]["seq"]) if emails else None
        store.log_event("global", "agent", "primitive.list_emails", count=len(emails))
        return {
            "emails": [_compact_email(e, full=full) for e in emails],
            "cursor": next_cursor,
            "total": len(emails),
        }

    if name == "searchEmails":
        direction = args.get("direction", "all")
        dir_filter = None if direction == "all" else direction
        limit = int(args.get("limit") or 50)
        rows = store.list_emails(direction=dir_filter, limit=500)
        q = (args.get("q") or "").lower().strip()
        f_from = (args.get("from") or "").lower().strip()
        f_to = (args.get("to") or "").lower().strip()
        f_sub = (args.get("subject") or "").lower().strip()
        f_body = (args.get("body") or "").lower().strip()
        f_thr = args.get("thread_id")
        matched = []
        for e in rows:
            if f_thr and e["thread_id"] != f_thr:
                continue
            if f_from and f_from not in e["from"].lower():
                continue
            if f_to and f_to not in e["to"].lower():
                continue
            if f_sub and f_sub not in e["subject"].lower():
                continue
            if f_body and f_body not in e["body_text"].lower():
                continue
            if q and q not in f"{e['from']} {e['to']} {e['subject']} {e['body_text']}".lower():
                continue
            matched.append(e)
            if len(matched) >= limit:
                break
        full = bool(args.get("full", False))
        store.log_event("global", "agent", "primitive.search_emails", query=q, count=len(matched))
        return {"emails": [_compact_email(e, full=full) for e in matched], "cursor": None, "total": len(matched)}

    if name == "getEmail":
        e = store.get_email(str(args["id"]))
        if not e:
            raise ValueError(f"Email not found: {args['id']}")
        store.log_event(e["site_id"], "agent", "primitive.get_email", email_id=e["id"])
        return _full_email(e, max_chars=args.get("max_chars"), offset=int(args.get("offset") or 0))

    if name == "sendEmail":
        to_addr = str(args["to"])
        subject = str(args["subject"])
        body_text = str(args.get("body_text") or "")
        body_html = str(args.get("body_html") or "")
        from_addr = args.get("from")
        in_reply_to = args.get("in_reply_to")
        thread_id = None
        site_id = "global"
        if in_reply_to:
            orig = store.get_email(str(in_reply_to))
            if orig:
                thread_id = orig["thread_id"]
                site_id = orig["site_id"]
        sent, reply = _send_mail_core(
            store,
            to_addr=to_addr,
            subject=subject,
            body_text=body_text,
            body_html=body_html,
            from_addr=from_addr,
            thread_id=thread_id,
            reply_to_id=in_reply_to,
            site_id=site_id,
        )
        out: dict[str, Any] = {
            "id": sent["id"],
            "thread_id": sent["thread_id"],
            "status": "sent",
            "from": sent["from"],
            "to": sent["to"],
            "subject": sent["subject"],
        }
        if args.get("await_reply") and reply is not None:
            out["reply"] = _full_email(reply)
        return out

    if name == "replyToEmail":
        orig = store.get_email(str(args["id"]))
        if not orig:
            raise ValueError(f"Email not found: {args['id']}")
        subj = orig["subject"] if orig["subject"].lower().startswith("re:") else f"Re: {orig['subject']}"
        sent, reply = _send_mail_core(
            store,
            to_addr=orig["from"],
            subject=subj,
            body_text=str(args.get("body_text") or ""),
            body_html=str(args.get("body_html") or ""),
            from_addr=args.get("from"),
            thread_id=orig["thread_id"],
            reply_to_id=orig["id"],
            site_id=orig["site_id"],
        )
        out = {
            "id": sent["id"],
            "thread_id": sent["thread_id"],
            "status": "sent",
            "from": sent["from"],
            "to": sent["to"],
            "subject": sent["subject"],
        }
        if args.get("await_reply") and reply is not None:
            out["reply"] = _full_email(reply)
        return out

    if name == "listSentEmails":
        limit = int(args.get("limit") or 50)
        full = bool(args.get("full", False))
        emails = store.list_emails(direction="out", limit=limit)
        return {"emails": [_compact_email(e, full=full) for e in emails], "cursor": None, "total": len(emails)}

    if name == "getSentEmail":
        e = store.get_email(str(args["id"]))
        if not e or e["direction"] != "out":
            raise ValueError(f"Sent email not found: {args['id']}")
        return _full_email(e)

    if name == "awaitReply":
        sent = store.get_email(str(args["id"]))
        if not sent:
            raise ValueError(f"Email not found: {args['id']}")
        thread = store.get_thread_emails(sent["thread_id"])
        replies = [m for m in thread if m["direction"] == "in" and m["seq"] > sent["seq"]]
        if replies:
            return {"replied": True, "reply": _full_email(replies[-1])}
        return {"replied": False, "reply": None}

    if name == "getConversation":
        ident = str(args["id"])
        e = store.get_email(ident)
        tid = e["thread_id"] if e else ident
        msgs = store.get_thread_emails(tid)
        return {"thread_id": tid, "emails": [_full_email(m) for m in msgs]}

    raise ValueError(f"Unknown Primitive MCP tool: {name}")


def build_primitive_router(store: BenchStore) -> APIRouter:
    router = APIRouter(prefix="/primitive", tags=["primitive-mock"])

    # ---------- Streamable HTTP MCP endpoint (/primitive/mcp) ----------
    @router.post("/mcp")
    async def primitive_mcp(request: Request) -> Response:
        body = await request.json()
        method = body.get("method")
        req_id = body.get("id")
        params = body.get("params") or {}

        headers = {"Mcp-Protocol-Version": MCP_PROTOCOL_VERSION}

        if method == "notifications/initialized":
            return Response(status_code=202, headers=headers)

        if method == "ping":
            return JSONResponse({"jsonrpc": "2.0", "id": req_id, "result": {}}, headers=headers)

        if method == "initialize":
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": MCP_PROTOCOL_VERSION,
                        "capabilities": {"tools": {"listChanged": False}},
                        "serverInfo": {"name": "primitive", "version": "0.3.0-harbor-mock"},
                    },
                },
                headers=headers,
            )

        if method == "tools/list":
            return JSONResponse(
                {"jsonrpc": "2.0", "id": req_id, "result": {"tools": PRIMITIVE_MCP_TOOLS}},
                headers=headers,
            )

        if method == "tools/call":
            tool_name = params.get("name", "")
            tool_args = params.get("arguments") or {}
            try:
                res = dispatch_primitive_tool(store, tool_name, tool_args)
                return JSONResponse(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}],
                            "structuredContent": res,
                            "isError": False,
                        },
                    },
                    headers=headers,
                )
            except Exception as exc:
                return JSONResponse(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "content": [{"type": "text", "text": json.dumps({"error": str(exc)})}],
                            "isError": True,
                        },
                    },
                    headers=headers,
                )

        return JSONResponse(
            {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Unknown method {method}"}},
            status_code=200,
            headers=headers,
        )

    # ---------- v1 REST API (/primitive/v1/*) ----------
    @router.get("/v1/account")
    def rest_account() -> dict[str, Any]:
        return _account_payload()

    @router.get("/v1/inbox/status")
    def rest_inbox_status() -> dict[str, Any]:
        return _inbox_status_payload(store)

    @router.get("/v1/emails")
    def rest_list_emails(
        since: str | None = Query(default=None),
        cursor: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=100),
        search: str | None = Query(default=None),
        full: bool = Query(default=False),
    ) -> dict[str, Any]:
        return dispatch_primitive_tool(
            store,
            "listEmails",
            {"since": since, "cursor": cursor, "limit": limit, "search": search, "full": full},
        )

    @router.get("/v1/emails/{email_id}")
    def rest_get_email(email_id: str) -> dict[str, Any]:
        try:
            return dispatch_primitive_tool(store, "getEmail", {"id": email_id, "full": True})
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @router.post("/v1/send-mail")
    async def rest_send_mail(request: Request) -> dict[str, Any]:
        payload = await request.json()
        to_addr = payload.get("to")
        subject = payload.get("subject")
        if not to_addr or not subject:
            raise HTTPException(status_code=400, detail="'to' and 'subject' are required")
        return dispatch_primitive_tool(
            store,
            "sendEmail",
            {
                "from": payload.get("from"),
                "to": to_addr,
                "subject": subject,
                "body_text": payload.get("body_text") or payload.get("text") or "",
                "body_html": payload.get("body_html") or payload.get("html") or "",
                "in_reply_to": payload.get("in_reply_to"),
                "await_reply": bool(payload.get("await_reply", False)),
            },
        )

    return router
