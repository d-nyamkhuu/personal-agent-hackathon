"""Photon 2.0 transport: iMessage in over the WebSocket event stream, replies out over the REST API.

All conversation logic lives in `chat.ChatBridge`; this module only receives, filters and sends.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import socketio
from photon_api import ApiError, AsyncPhoton
from photon_api.rpc_generated import SendMessageInput

from .chat import ChatBridge
from .config import DEFAULT_PHOTON_VERSION, AgentConfig

API_VERSION = DEFAULT_PHOTON_VERSION
CURSOR_STALE_AFTER = timedelta(days=7)
MAX_QUEUED_DELIVERIES = 128

logger = logging.getLogger("agent.photon")


def handles_match(actual: str, expected: str) -> bool:
    if "@" in expected or "@" in actual:
        return actual.strip().lower() == expected.strip().lower()
    return actual.strip() == expected.strip()


def extract_allowed_message(
    event: Any,
    *,
    agent_handle: str,
    test_sender: str | None = None,
    allowed_senders: tuple[str, ...] | None = None,
    allowed_platforms: tuple[str, ...] = ("imessage",),
    allow_any_sender: bool = False,
) -> tuple[dict[str, Any] | None, str | None]:
    """Validate an inbound Photon 2.0 event against static sender, platform, and anti-loop filters.

    Fails closed: with no sender allowlist configured, every message is rejected unless
    `allow_any_sender` is explicitly set (PHOTON_ALLOW_ANY_SENDER=1).
    """
    if not isinstance(event, dict):
        return None, "non_dict_event"
    if event.get("type") != "message.received":
        return None, f"event_type:{event.get('type', 'unknown')}"

    data = event.get("data")
    msg = data.get("object") if isinstance(data, dict) else None
    if not isinstance(msg, dict):
        return None, "missing_message_object"

    platform = msg.get("platform")
    if not isinstance(platform, str) or platform.lower() not in {p.lower() for p in allowed_platforms}:
        return None, f"disallowed_platform:{platform}"

    status = msg.get("status")
    if status is not None and status != "received":
        return None, f"non_received_status:{status}"

    sent_by, received_by, space, content = msg.get("sentBy"), msg.get("receivedBy"), msg.get("space"), msg.get("content")
    if not all(isinstance(x, dict) for x in (sent_by, received_by, space, content)):
        return None, "incomplete_message_structure"
    if sent_by.get("platform") != platform or received_by.get("platform") != platform or space.get("platform") != platform:
        return None, "mismatched_nested_platform"
    if sent_by.get("kind") != "human":
        return None, "non_human_sender"
    if received_by.get("kind") != "agent":
        return None, "non_agent_recipient"

    received_by_id = received_by.get("id")
    if not isinstance(received_by_id, str) or not received_by_id:
        return None, "missing_recipient_id"
    if sent_by.get("id") == received_by_id:
        return None, "self_message"

    received_handle = received_by.get("handle")
    if agent_handle and (not isinstance(received_handle, str) or not handles_match(received_handle, agent_handle)):
        return None, "recipient_handle_mismatch"
    if space.get("kind") != "direct":
        return None, "non_direct_space"

    allowlist = [s for s in (allowed_senders or ()) if s]
    if test_sender:
        allowlist.append(test_sender)
    if allowlist:
        sender_handle = sent_by.get("handle")
        if not isinstance(sender_handle, str) or not any(handles_match(sender_handle, a) for a in allowlist):
            return None, "sender_not_in_allowlist"
    elif not allow_any_sender:
        return None, "no_sender_allowlist_configured"

    if content.get("type") != "text" or content.get("format") != "plain":
        return None, f"non_plain_text_content:{content.get('type', 'unknown')}"
    text = content.get("text")
    if not isinstance(text, str) or not text.strip():
        return None, "empty_text"
    if not (isinstance(msg.get("id"), str) and msg["id"] and isinstance(space.get("id"), str) and space["id"]):
        return None, "missing_message_or_space_id"
    return msg, None


def get_line_type(msg: dict[str, Any]) -> str:
    received_by = msg.get("receivedBy")
    if isinstance(received_by, dict) and isinstance(received_by.get("details"), dict):
        lt = received_by["details"].get("type")
        if isinstance(lt, str) and lt:
            return lt
    return "unknown"


def load_cursor(cursor_file: Path, *, now: datetime | None = None) -> tuple[int, bool]:
    if not cursor_file.exists():
        return 0, False
    raw = cursor_file.read_text(encoding="utf-8").strip()
    if not raw:
        return 0, False
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return int(raw), False
    if isinstance(payload, int):
        return payload, False

    seq = int(payload.get("seq", 0))
    saved_at_raw = payload.get("savedAt")
    is_stale = False
    if isinstance(saved_at_raw, str):
        try:
            saved_at = datetime.fromisoformat(saved_at_raw.replace("Z", "+00:00"))
            if saved_at.tzinfo is None:
                saved_at = saved_at.replace(tzinfo=timezone.utc)
            is_stale = ((now or datetime.now(timezone.utc)) - saved_at) > CURSOR_STALE_AFTER
        except ValueError:
            pass
    return seq, is_stale


def save_cursor(cursor_file: Path, seq: int) -> None:
    cursor_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = cursor_file.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps({"seq": seq, "savedAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")}) + "\n",
        encoding="utf-8",
    )
    tmp.replace(cursor_file)


async def send_photon_reply(
    photon: AsyncPhoton,
    *,
    project_id: str,
    space_id: str,
    sender_id: str,
    text: str,
    idempotency_key: str,
) -> None:
    payload = SendMessageInput.model_validate(
        {
            "path": {"id": project_id},
            "headers": {"Idempotency-Key": idempotency_key[:250]},
            "body": {
                "spaceId": space_id,
                "senderId": sender_id,
                "content": {"type": "text", "format": "plain", "text": text},
            },
        }
    )
    try:
        resp = await photon.raw.projects.send_message(payload)
        logger.info("Photon reply accepted (spaceId=%s, status=%s)", space_id, resp.status)
    except ApiError as err:
        logger.error("Photon reply failed (spaceId=%s, status=%s)", space_id, err.status)
        raise


async def run_photon_server(config: AgentConfig) -> None:
    """Run the live Photon 2.0 WebSocket daemon; each allowed message goes to a `ChatBridge`."""
    if not config.photon.is_configured:
        raise RuntimeError("Set PHOTON_PROJECT_ID, PHOTON_API_KEY, and PHOTON_AGENT_HANDLE in .env.local.")

    cursor, is_stale = load_cursor(config.photon.cursor_file)
    last_queued = cursor
    deliveries: asyncio.Queue[tuple[Any, int]] = asyncio.Queue(maxsize=MAX_QUEUED_DELIVERIES)
    stop_event = asyncio.Event()
    bridge = ChatBridge(config)

    logger.info(
        "Starting CancelGuard Photon agent (projectId=%s, platforms=%s, startCursor=%d)",
        config.photon.project_id,
        ",".join(config.photon.allowed_platforms),
        cursor,
    )
    if is_stale:
        logger.warning("Saved stream cursor is older than 7 days (cursor=%d).", cursor)

    sio = socketio.AsyncClient()

    @sio.event
    async def connect() -> None:
        nonlocal cursor, last_queued
        acked = asyncio.Event()

        def on_subscribe(result: Any) -> None:
            nonlocal cursor, last_queued
            if not isinstance(result, dict) or not result.get("ok") or result.get("apiVersion") != API_VERSION:
                logger.error("Stream subscribe failed: %s", result)
                os._exit(1)
            start_seq = int(result.get("startSeq") or 0)
            logger.info("Stream subscribed (ok=true, apiVersion=%s, startSeq=%d)", API_VERSION, start_seq)
            if cursor == 0 and start_seq > 0:
                save_cursor(config.photon.cursor_file, start_seq)
                cursor = start_seq
                last_queued = max(last_queued, start_seq)
            acked.set()

        await sio.emit("subscribe", {"startSeq": cursor, "apiVersion": API_VERSION}, callback=on_subscribe)
        try:
            await asyncio.wait_for(acked.wait(), timeout=10)
        except asyncio.TimeoutError:
            logger.error("Stream subscribe timed out")
            os._exit(1)

    @sio.on("delivery")
    def delivery(event: Any, metadata: Any) -> None:
        nonlocal last_queued
        if not isinstance(metadata, dict) or "seq" not in metadata:
            return
        seq = int(metadata["seq"])
        if seq <= last_queued:
            return
        try:
            deliveries.put_nowait((event, seq))
            last_queued = seq
        except asyncio.QueueFull:
            os._exit(1)

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    async with AsyncPhoton(
        base_url=config.photon.api_origin,
        headers={"Authorization": f"Bearer {config.photon.api_key}", "Photon-Version": API_VERSION},
    ) as photon:
        await sio.connect(
            config.photon.api_origin,
            socketio_path=f"/v1/projects/{config.photon.project_id}/events/ws",
            transports=["websocket"],
            headers={"Authorization": f"Bearer {config.photon.api_key}"},
        )

        async def worker() -> None:
            nonlocal cursor
            while True:
                event, seq = await deliveries.get()
                if seq <= cursor:
                    continue
                try:
                    msg, skip_reason = extract_allowed_message(
                        event,
                        agent_handle=config.photon.agent_handle,
                        allowed_senders=config.photon.allowed_senders,
                        allowed_platforms=config.photon.allowed_platforms,
                        allow_any_sender=config.photon.allow_any_sender,
                    )
                    if msg is None:
                        logger.info("Skipped Photon event (seq=%d, reason=%s)", seq, skip_reason)
                    else:
                        space_id = str(msg["space"]["id"])
                        sender_id = str(msg["receivedBy"]["id"])
                        logger.info("Inbound Photon message (platform=%s, messageId=%s)", msg["platform"], msg["id"])

                        async def _reply(reply_text: str, suffix: str) -> None:
                            await send_photon_reply(
                                photon,
                                project_id=config.photon.project_id,
                                space_id=space_id,
                                sender_id=sender_id,
                                text=reply_text,
                                idempotency_key=f"reply:{suffix}",
                            )

                        await bridge.handle_message(
                            space_id=space_id,
                            user_id=str(msg["sentBy"].get("id") or "human"),
                            platform=str(msg["platform"]),
                            text=str(msg["content"]["text"]),
                            message_id=str(msg["id"]),
                            send_reply=_reply,
                        )
                    if seq > cursor:
                        save_cursor(config.photon.cursor_file, seq)
                        cursor = seq
                except Exception as err:
                    logger.error("Event processing error (seq=%d, error=%s)", seq, type(err).__name__)
                    os._exit(1)

        worker_task = asyncio.create_task(worker())
        try:
            await stop_event.wait()
        finally:
            worker_task.cancel()
            for task in list(bridge.active_tasks.values()):
                task.cancel()
            bridge.agent.close()
            await sio.disconnect()
            logger.info("CancelGuard Photon agent stopped cleanly")
