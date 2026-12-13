"""Starter Photon 2.0 iMessage agent over the Socket.IO WebSocket event stream."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import socketio
from dotenv import load_dotenv
from photon_api import ApiError, AsyncPhoton
from photon_api.rpc_generated import SendMessageInput

API_VERSION = "2026-07-01"
CURSOR_STALE_AFTER = timedelta(days=7)
DEFAULT_API_ORIGIN = "https://api.photon.codes"
DEFAULT_CURSOR_FILE = Path(".photon/cursor.json")
DEFAULT_ENV_FILE = ".env.local"
MAX_QUEUED_DELIVERIES = 128

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)
logger = logging.getLogger("photon.imessage-agent")


@dataclass(frozen=True)
class AgentConfig:
    project_id: str
    api_key: str
    agent_handle: str
    test_sender: str | None
    api_origin: str
    cursor_file: Path
    loaded_env_vars: tuple[str, ...]


def load_config(env_file: str = DEFAULT_ENV_FILE) -> AgentConfig:
    """Load required configuration from .env.local and the process environment."""
    load_dotenv(env_file, override=False)

    required = ("PHOTON_PROJECT_ID", "PHOTON_API_KEY", "PHOTON_AGENT_HANDLE")
    missing = [name for name in required if not os.environ.get(name, "").strip()]
    if missing:
        raise RuntimeError(
            f"Missing required environment variable(s): {', '.join(missing)}. "
            f"Configure them in {env_file} or the environment."
        )

    test_sender = os.environ.get("PHOTON_TEST_SENDER", "").strip() or None
    loaded_names = [
        name
        for name in (
            "PHOTON_PROJECT_ID",
            "PHOTON_API_KEY",
            "PHOTON_AGENT_HANDLE",
            "PHOTON_TEST_SENDER",
            "PHOTON_API_ORIGIN",
            "PHOTON_CURSOR_FILE",
        )
        if os.environ.get(name, "").strip()
    ]

    return AgentConfig(
        project_id=os.environ["PHOTON_PROJECT_ID"].strip(),
        api_key=os.environ["PHOTON_API_KEY"].strip(),
        agent_handle=os.environ["PHOTON_AGENT_HANDLE"].strip(),
        test_sender=test_sender,
        api_origin=os.environ.get("PHOTON_API_ORIGIN", DEFAULT_API_ORIGIN).strip()
        or DEFAULT_API_ORIGIN,
        cursor_file=Path(
            os.environ.get("PHOTON_CURSOR_FILE", str(DEFAULT_CURSOR_FILE)).strip()
            or str(DEFAULT_CURSOR_FILE)
        ),
        loaded_env_vars=tuple(loaded_names),
    )


def handles_match(actual: str, expected: str) -> bool:
    """Compare handles; emails are compared case-insensitively."""
    if "@" in expected or "@" in actual:
        return actual.strip().lower() == expected.strip().lower()
    return actual.strip() == expected.strip()


def extract_allowed_message(
    event: Any,
    *,
    agent_handle: str,
    test_sender: str | None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Validate an incoming event against the static iMessage allowlist.

    Returns (message_dict, None) when allowed, or (None, skip_reason) otherwise.
    Never logs or returns secrets, message text, or PII in skip_reason.
    """
    if not isinstance(event, dict):
        return None, "non_dict_event"

    if event.get("type") != "message.received":
        return None, f"event_type:{event.get('type', 'unknown')}"

    data = event.get("data")
    if not isinstance(data, dict):
        return None, "missing_data"

    msg = data.get("object")
    if not isinstance(msg, dict):
        return None, "missing_message_object"

    if msg.get("platform") != "imessage":
        return None, "non_imessage_platform"

    status = msg.get("status")
    if status is not None and status != "received":
        return None, f"non_received_status:{status}"

    sent_by = msg.get("sentBy")
    received_by = msg.get("receivedBy")
    space = msg.get("space")
    content = msg.get("content")
    if not (
        isinstance(sent_by, dict)
        and isinstance(received_by, dict)
        and isinstance(space, dict)
        and isinstance(content, dict)
    ):
        return None, "incomplete_message_structure"

    if (
        sent_by.get("platform") != "imessage"
        or received_by.get("platform") != "imessage"
        or space.get("platform") != "imessage"
    ):
        return None, "mismatched_nested_platform"

    if sent_by.get("kind") != "human":
        return None, "non_human_sender"

    if received_by.get("kind") != "agent":
        return None, "non_agent_recipient"

    sent_by_id = sent_by.get("id")
    received_by_id = received_by.get("id")
    if not isinstance(received_by_id, str) or not received_by_id:
        return None, "missing_recipient_id"

    if sent_by_id == received_by_id:
        return None, "self_message"

    received_handle = received_by.get("handle")
    if not isinstance(received_handle, str) or not handles_match(
        received_handle, agent_handle
    ):
        return None, "recipient_handle_mismatch"

    if space.get("kind") != "direct":
        return None, "non_direct_space"

    if test_sender is not None:
        sender_handle = sent_by.get("handle")
        if not isinstance(sender_handle, str) or not handles_match(
            sender_handle, test_sender
        ):
            return None, "sender_not_in_allowlist"

    if content.get("type") != "text" or content.get("format") != "plain":
        return None, f"non_plain_text_content:{content.get('type', 'unknown')}"

    text = content.get("text")
    if not isinstance(text, str) or not text.strip():
        return None, "empty_text"

    message_id = msg.get("id")
    space_id = space.get("id")
    if not (isinstance(message_id, str) and message_id and isinstance(space_id, str) and space_id):
        return None, "missing_message_or_space_id"

    return msg, None


def get_line_type(msg: dict[str, Any]) -> str:
    """Safely extract receivedBy.details.type ('shared' or 'dedicated')."""
    received_by = msg.get("receivedBy")
    if isinstance(received_by, dict):
        details = received_by.get("details")
        if isinstance(details, dict):
            line_type = details.get("type")
            if isinstance(line_type, str) and line_type:
                return line_type
    return "unknown"


def load_cursor(
    cursor_file: Path, *, now: datetime | None = None
) -> tuple[int, bool]:
    """Load the saved cursor sequence and report whether it is older than 7 days."""
    if not cursor_file.exists():
        return 0, False

    raw = cursor_file.read_text(encoding="utf-8").strip()
    if not raw:
        return 0, False

    current_time = now or datetime.now(timezone.utc)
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
            is_stale = (current_time - saved_at) > CURSOR_STALE_AFTER
        except ValueError:
            is_stale = False

    return seq, is_stale


def save_cursor(cursor_file: Path, seq: int) -> None:
    """Persist cursor and save timestamp atomically outside Git."""
    cursor_file.parent.mkdir(parents=True, exist_ok=True)
    temporary = cursor_file.with_suffix(".json.tmp")
    payload = {
        "seq": seq,
        "savedAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }
    temporary.write_text(json.dumps(payload) + "\n", encoding="utf-8")
    temporary.replace(cursor_file)


async def handle_event(
    event: Any,
    *,
    photon: AsyncPhoton,
    config: AgentConfig,
) -> None:
    """Handle one delivered event idempotently without logging secrets or PII."""
    msg, skip_reason = extract_allowed_message(
        event,
        agent_handle=config.agent_handle,
        test_sender=config.test_sender,
    )
    if msg is None:
        msg_id = None
        if isinstance(event, dict):
            data = event.get("data")
            if isinstance(data, dict) and isinstance(data.get("object"), dict):
                msg_id = data["object"].get("id")
        logger.info(
            "Skipped event (reason=%s, messageId=%s)",
            skip_reason,
            msg_id or "n/a",
        )
        return

    message_id: str = msg["id"]
    space_id: str = msg["space"]["id"]
    sender_id: str = msg["receivedBy"]["id"]
    line_type = get_line_type(msg)
    incoming_text: str = msg["content"]["text"]
    reply_text = f"Photon is connected. You said: {incoming_text}"

    logger.info(
        "Handling inbound iMessage (messageId=%s, lineType=%s)",
        message_id,
        line_type,
    )

    payload = SendMessageInput.model_validate(
        {
            "path": {"id": config.project_id},
            "headers": {"Idempotency-Key": f"reply:{message_id}"},
            "body": {
                "spaceId": space_id,
                "senderId": sender_id,
                "parentMessageId": message_id,
                "content": {
                    "type": "text",
                    "format": "plain",
                    "text": reply_text,
                },
            },
        }
    )

    try:
        raw_response = await photon.raw.projects.send_message(payload)
    except ApiError as error:
        logger.error(
            "Reply failed (messageId=%s, lineType=%s, status=%s, requestId=%s)",
            message_id,
            line_type,
            error.status,
            error.request_id or "unknown",
        )
        raise

    reply_id = getattr(raw_response.data, "id", "unknown")
    reply_status = getattr(raw_response.data, "status", "accepted")
    logger.info(
        "Reply accepted (messageId=%s, lineType=%s, httpStatus=%s, replyId=%s, replyStatus=%s, requestId=%s)",
        message_id,
        line_type,
        raw_response.status,
        reply_id,
        reply_status,
        raw_response.request_id or "unknown",
    )


async def run_agent(config: AgentConfig) -> None:
    cursor, is_stale = load_cursor(config.cursor_file)
    last_queued = cursor
    deliveries: asyncio.Queue[tuple[Any, int]] = asyncio.Queue(
        maxsize=MAX_QUEUED_DELIVERIES
    )
    stop_event = asyncio.Event()

    logger.info(
        "Starting Photon iMessage agent (projectId=%s, envVars=%s, senderFilter=%s, startCursor=%d)",
        config.project_id,
        ",".join(config.loaded_env_vars),
        "shared-test-sender" if config.test_sender else "open",
        cursor,
    )
    if is_stale:
        logger.warning(
            "Saved stream cursor is older than 7 days (cursor=%d). "
            "WebSocket replay retains at most 7 days; read any missed messages via listMessages.",
            cursor,
        )

    sio = socketio.AsyncClient()

    @sio.event
    async def connect() -> None:
        nonlocal cursor, last_queued
        acknowledged = asyncio.Event()

        def on_subscribe(result: Any) -> None:
            nonlocal cursor, last_queued
            if not isinstance(result, dict) or not result.get("ok"):
                error_code = (
                    result.get("error", {}).get("code", "unknown")
                    if isinstance(result, dict)
                    and isinstance(result.get("error"), dict)
                    else "invalid_ack"
                )
                logger.error("Stream subscribe failed (errorCode=%s)", error_code)
                os._exit(1)

            ack_version = result.get("apiVersion")
            if ack_version != API_VERSION:
                logger.error(
                    "Stream subscribe returned unexpected apiVersion (expected=%s, actual=%s)",
                    API_VERSION,
                    ack_version,
                )
                os._exit(1)

            start_seq = int(result.get("startSeq") or 0)
            logger.info(
                "Stream subscribed (ok=true, apiVersion=%s, startSeq=%d)",
                ack_version,
                start_seq,
            )

            if cursor == 0 and start_seq > 0:
                try:
                    save_cursor(config.cursor_file, start_seq)
                except OSError as error:
                    logger.error("Failed to save initial cursor (%s)", type(error).__name__)
                    os._exit(1)
                cursor = start_seq
                last_queued = max(last_queued, start_seq)

            acknowledged.set()

        await sio.emit(
            "subscribe",
            {"startSeq": cursor, "apiVersion": API_VERSION},
            callback=on_subscribe,
        )
        try:
            await asyncio.wait_for(acknowledged.wait(), timeout=10)
        except asyncio.TimeoutError:
            logger.error("Stream subscribe timed out; restart from saved cursor")
            os._exit(1)

    @sio.event
    async def disconnect() -> None:
        logger.info("Stream disconnected; waiting for Socket.IO reconnect")

    @sio.on("delivery")
    def delivery(event: Any, metadata: Any) -> None:
        nonlocal last_queued
        if not isinstance(metadata, dict) or "seq" not in metadata:
            logger.warning("Ignored malformed delivery metadata")
            return
        seq = int(metadata["seq"])
        if seq <= last_queued:
            return
        try:
            deliveries.put_nowait((event, seq))
            last_queued = seq
        except asyncio.QueueFull:
            logger.error("Delivery queue full; exiting so restart replays from saved cursor")
            os._exit(1)

    @sio.on("delivery_error")
    def delivery_error(error: Any) -> None:
        code = error.get("code", "unknown") if isinstance(error, dict) else "unknown"
        logger.error("Stream delivery_error (code=%s)", code)

    @sio.event
    def connect_error(data: Any) -> None:
        logger.error("Stream connect_error (%s)", type(data).__name__)

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    async with AsyncPhoton(
        base_url=config.api_origin,
        headers={
            "Authorization": f"Bearer {config.api_key}",
            "Photon-Version": API_VERSION,
        },
    ) as photon:
        await sio.connect(
            config.api_origin,
            socketio_path=f"/v1/projects/{config.project_id}/events/ws",
            transports=["websocket"],
            headers={"Authorization": f"Bearer {config.api_key}"},
        )

        async def worker() -> None:
            nonlocal cursor
            while True:
                event, seq = await deliveries.get()
                if seq <= cursor:
                    continue
                try:
                    await handle_event(event, photon=photon, config=config)
                    if seq > cursor:
                        save_cursor(config.cursor_file, seq)
                        cursor = seq
                except Exception as error:
                    logger.error(
                        "Stopping after event processing error (seq=%d, errorType=%s)",
                        seq,
                        type(error).__name__,
                    )
                    os._exit(1)

        worker_task = asyncio.create_task(worker())
        try:
            await stop_event.wait()
        finally:
            worker_task.cancel()
            await sio.disconnect()
            logger.info("Agent stopped cleanly")


def main() -> None:
    config = load_config()
    asyncio.run(run_agent(config))


if __name__ == "__main__":
    main()
