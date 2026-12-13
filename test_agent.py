"""Unit tests for the Photon iMessage starter agent."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from agent import extract_allowed_message, get_line_type, load_cursor, save_cursor


def make_message_event(**overrides: object) -> dict:
    msg = {
        "id": "pho_msg_01test",
        "platform": "imessage",
        "status": "received",
        "space": {"id": "pho_spc_01test", "platform": "imessage", "kind": "direct"},
        "sentBy": {
            "id": "pho_usr_human",
            "platform": "imessage",
            "kind": "human",
            "handle": "+14155551234",
        },
        "receivedBy": {
            "id": "pho_usr_agent",
            "platform": "imessage",
            "kind": "agent",
            "handle": "+16285559999",
            "details": {"type": "shared"},
        },
        "content": {"type": "text", "format": "plain", "text": "Hello Photon"},
    }
    msg.update(overrides)
    return {"id": "evt_1", "type": "message.received", "data": {"object": msg}}


class TestAgentFiltering(unittest.TestCase):
    def test_allows_matching_shared_imessage(self) -> None:
        event = make_message_event()
        msg, reason = extract_allowed_message(
            event, agent_handle="+16285559999", test_sender="+14155551234"
        )
        self.assertIsNotNone(msg)
        self.assertIsNone(reason)
        self.assertEqual(get_line_type(msg), "shared")

    def test_case_insensitive_email_sender(self) -> None:
        event = make_message_event()
        event["data"]["object"]["sentBy"]["handle"] = "User@Example.COM"
        msg, reason = extract_allowed_message(
            event, agent_handle="+16285559999", test_sender="user@example.com"
        )
        self.assertIsNotNone(msg)
        self.assertIsNone(reason)

    def test_rejects_unknown_sender(self) -> None:
        event = make_message_event()
        event["data"]["object"]["sentBy"]["handle"] = "+14155550000"
        msg, reason = extract_allowed_message(
            event, agent_handle="+16285559999", test_sender="+14155551234"
        )
        self.assertIsNone(msg)
        self.assertEqual(reason, "sender_not_in_allowlist")

    def test_rejects_agent_sender_to_prevent_loops(self) -> None:
        event = make_message_event()
        event["data"]["object"]["sentBy"]["kind"] = "agent"
        msg, reason = extract_allowed_message(
            event, agent_handle="+16285559999", test_sender="+14155551234"
        )
        self.assertIsNone(msg)
        self.assertEqual(reason, "non_human_sender")

    def test_rejects_group_space(self) -> None:
        event = make_message_event()
        event["data"]["object"]["space"]["kind"] = "group"
        msg, reason = extract_allowed_message(
            event, agent_handle="+16285559999", test_sender="+14155551234"
        )
        self.assertIsNone(msg)
        self.assertEqual(reason, "non_direct_space")

    def test_survives_reaction_edit_attachment_and_unknown_payloads(self) -> None:
        for payload in (
            None,
            "not-a-dict",
            {"type": "message.updated"},
            {"type": "message.received", "data": None},
            make_message_event(content={"type": "reaction", "reaction": "love"}),
            make_message_event(content={"type": "attachment", "attachments": []}),
            make_message_event(content={"type": "edit", "text": "edited"}),
            make_message_event(platform="sms"),
        ):
            msg, reason = extract_allowed_message(
                payload, agent_handle="+16285559999", test_sender="+14155551234"
            )
            self.assertIsNone(msg)
            self.assertIsNotNone(reason)


class TestCursorPersistence(unittest.TestCase):
    def test_save_and_load_fresh_cursor(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cursor_file = Path(tmp) / "cursor.json"
            save_cursor(cursor_file, 42)
            seq, stale = load_cursor(cursor_file)
            self.assertEqual(seq, 42)
            self.assertFalse(stale)

    def test_detects_stale_cursor_over_7_days(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cursor_file = Path(tmp) / "cursor.json"
            old_ts = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
            cursor_file.write_text(
                json.dumps({"seq": 99, "savedAt": old_ts}), encoding="utf-8"
            )
            seq, stale = load_cursor(cursor_file)
            self.assertEqual(seq, 99)
            self.assertTrue(stale)


if __name__ == "__main__":
    unittest.main()
