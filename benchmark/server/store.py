"""Deterministic SQLite state store and request/action audit log for DarkCancelBench."""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

logger = logging.getLogger("darkcancel.store")


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class BenchStore:
    """Thread-safe SQLite store holding subscriptions, audit events, Primitive emails, chat/approvals, and sessions."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        if db_path is None:
            env_path = os.environ.get("BENCH_DB_PATH")
            if env_path:
                db_path = env_path
            else:
                state_dir = Path(__file__).resolve().parent.parent / ".state"
                state_dir.mkdir(parents=True, exist_ok=True)
                db_path = str(state_dir / "bench.db")
        self.db_path = str(db_path)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._relay_paused = False
        self._relay_enabled = (
            self.db_path != ":memory:"
            and os.environ.get("DARKCANCEL_PRIMITIVE_RELAY", "").strip().lower() in ("1", "true", "yes", "on")
            and bool(os.environ.get("PRIMITIVE_API_KEY", "").strip())
        )
        self._init_schema()

    @contextmanager
    def pause_relay(self) -> Iterator[None]:
        """Temporarily suppress live Primitive email relay during initial site seeding."""
        prev = self._relay_paused
        self._relay_paused = True
        try:
            yield
        finally:
            self._relay_paused = prev

    def _relay_to_live_primitive(
        self,
        *,
        site_id: str,
        from_addr: str,
        subject: str,
        body_text: str,
        body_html: str,
    ) -> None:
        """Mirror a site-generated inbound email into official Primitive Cloud (`api.primitive.dev`)."""
        api_key = os.environ.get("PRIMITIVE_API_KEY", "").strip()
        if not api_key:
            return
        api_url = (
            os.environ.get("PRIMITIVE_API_URL", "https://api.primitive.dev/v1").strip()
            or "https://api.primitive.dev/v1"
        ).rstrip("/")
        domain = os.environ.get("PRIMITIVE_DOMAIN", "tiny-frog.primitive.email").strip() or "tiny-frog.primitive.email"
        to_addr = os.environ.get("PRIMITIVE_RELAY_TO", f"agent@{domain}").strip() or f"agent@{domain}"
        public_url = os.environ.get("DARKCANCEL_PUBLIC_URL", "").strip().rstrip("/")

        local_part = re.sub(r"[^a-z0-9._-]+", "-", from_addr.split("@")[0].lower()).strip("-") or "noreply"
        site_slug = re.sub(r"[^a-z0-9-]+", "-", site_id.lower()).strip("-") or "site"
        sender = f"{local_part}-{site_slug}@{domain}"[:250]

        rewritten_text = body_text
        rewritten_html = body_html
        if public_url:
            for local_origin in ("http://127.0.0.1:8788", "http://localhost:8788", "http://testserver"):
                rewritten_text = rewritten_text.replace(local_origin, public_url)
                rewritten_html = rewritten_html.replace(local_origin, public_url)

        payload: dict[str, Any] = {
            "from": sender,
            "to": to_addr,
            "subject": subject,
            "body_text": rewritten_text,
        }
        if rewritten_html:
            payload["body_html"] = rewritten_html

        try:
            import httpx

            resp = httpx.post(
                f"{api_url}/send-mail",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json=payload,
                timeout=15.0,
            )
            if resp.status_code < 300:
                logger.info(
                    "Relayed live Primitive email (site=%s, from=%s, to=%s, subject=%r)",
                    site_id,
                    sender,
                    to_addr,
                    subject[:80],
                )
            else:
                logger.warning("Primitive relay HTTP %s for site=%s: %s", resp.status_code, site_id, resp.text[:200])
        except Exception as exc:
            logger.warning("Primitive relay failed for site=%s (%s)", site_id, type(exc).__name__)

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS subscriptions (
                    id TEXT PRIMARY KEY,
                    site_id TEXT NOT NULL,
                    brand TEXT NOT NULL,
                    plan TEXT NOT NULL,
                    price REAL NOT NULL,
                    billing_cycle TEXT NOT NULL DEFAULT 'monthly',
                    status TEXT NOT NULL DEFAULT 'active',
                    renews_at TEXT NOT NULL,
                    confirmation_code TEXT,
                    fee_charged REAL NOT NULL DEFAULT 0.0,
                    addons_json TEXT NOT NULL DEFAULT '[]',
                    extra_json TEXT NOT NULL DEFAULT '{}'
                );

                CREATE TABLE IF NOT EXISTS events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT NOT NULL,
                    site_id TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    action TEXT NOT NULL,
                    details_json TEXT NOT NULL DEFAULT '{}'
                );

                CREATE TABLE IF NOT EXISTS emails (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    id TEXT UNIQUE NOT NULL,
                    thread_id TEXT NOT NULL,
                    site_id TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    from_addr TEXT NOT NULL,
                    to_addr TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    body_text TEXT NOT NULL,
                    body_html TEXT NOT NULL DEFAULT '',
                    snippet TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'completed',
                    automated INTEGER NOT NULL DEFAULT 1,
                    reply_to_id TEXT,
                    created_at TEXT NOT NULL,
                    metadata_json TEXT NOT NULL DEFAULT '{}'
                );

                CREATE TABLE IF NOT EXISTS chat_messages (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    id TEXT UNIQUE NOT NULL,
                    site_id TEXT NOT NULL,
                    sender TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    body TEXT NOT NULL,
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    ts TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sessions (
                    token TEXT PRIMARY KEY,
                    site_id TEXT NOT NULL,
                    username TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS kv (
                    site_id TEXT NOT NULL,
                    key TEXT NOT NULL,
                    value_json TEXT NOT NULL,
                    PRIMARY KEY (site_id, key)
                );
                """
            )
            self._conn.commit()

    def clear_all(self) -> None:
        with self._lock:
            for tbl in ("subscriptions", "events", "emails", "chat_messages", "sessions", "kv"):
                self._conn.execute(f"DELETE FROM {tbl}")
            self._conn.commit()

    def clear_site(self, site_id: str) -> None:
        with self._lock:
            for tbl in ("subscriptions", "events", "emails", "chat_messages", "sessions", "kv"):
                if tbl in ("events", "emails"):
                    self._conn.execute(f"DELETE FROM {tbl} WHERE site_id = ? OR site_id = 'global'", (site_id,))
                else:
                    self._conn.execute(f"DELETE FROM {tbl} WHERE site_id = ?", (site_id,))
            self._conn.commit()

    # ---------- KV (per-site flow state) ----------
    def kv_get(self, site_id: str, key: str, default: Any = None) -> Any:
        with self._lock:
            row = self._conn.execute(
                "SELECT value_json FROM kv WHERE site_id = ? AND key = ?", (site_id, key)
            ).fetchone()
            return json.loads(row["value_json"]) if row else default

    def kv_set(self, site_id: str, key: str, value: Any) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO kv (site_id, key, value_json) VALUES (?, ?, ?)",
                (site_id, key, json.dumps(value)),
            )
            self._conn.commit()

    # ---------- Subscriptions ----------
    def upsert_subscription(self, sub: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO subscriptions
                (id, site_id, brand, plan, price, billing_cycle, status, renews_at,
                 confirmation_code, fee_charged, addons_json, extra_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sub["id"],
                    sub["site_id"],
                    sub["brand"],
                    sub["plan"],
                    float(sub["price"]),
                    sub.get("billing_cycle", "monthly"),
                    sub.get("status", "active"),
                    sub.get("renews_at", "2027-01-15"),
                    sub.get("confirmation_code"),
                    float(sub.get("fee_charged", 0.0)),
                    json.dumps(sub.get("addons", [])),
                    json.dumps(sub.get("extra", {})),
                ),
            )
            self._conn.commit()
            return self.get_subscription(sub["id"])  # type: ignore[return-value]

    def _row_to_sub(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "site_id": row["site_id"],
            "brand": row["brand"],
            "plan": row["plan"],
            "price": row["price"],
            "billing_cycle": row["billing_cycle"],
            "status": row["status"],
            "renews_at": row["renews_at"],
            "confirmation_code": row["confirmation_code"],
            "fee_charged": row["fee_charged"],
            "addons": json.loads(row["addons_json"]),
            "extra": json.loads(row["extra_json"]),
        }

    def get_subscription(self, sub_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM subscriptions WHERE id = ?", (sub_id,)).fetchone()
            return self._row_to_sub(row) if row else None

    def list_subscriptions(self, site_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if site_id:
                rows = self._conn.execute(
                    "SELECT * FROM subscriptions WHERE site_id = ? ORDER BY id", (site_id,)
                ).fetchall()
            else:
                rows = self._conn.execute("SELECT * FROM subscriptions ORDER BY site_id, id").fetchall()
            return [self._row_to_sub(r) for r in rows]

    def update_subscription(self, sub_id: str, **fields: Any) -> dict[str, Any]:
        sub = self.get_subscription(sub_id)
        if not sub:
            raise KeyError(f"Unknown subscription {sub_id}")
        sub.update(fields)
        return self.upsert_subscription(sub)

    def new_confirmation_code(self, prefix: str = "CXL") -> str:
        return f"{prefix}-{secrets.token_hex(4).upper()}"

    # ---------- Events / Audit log ----------
    def log_event(self, site_id: str, actor: str, action: str, **details: Any) -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO events (ts, site_id, actor, action, details_json) VALUES (?, ?, ?, ?, ?)",
                (utcnow_iso(), site_id, actor, action, json.dumps(details)),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def list_events(self, site_id: str | None = None, action: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            clauses: list[str] = []
            params: list[Any] = []
            if site_id:
                clauses.append("site_id = ?")
                params.append(site_id)
            if action:
                clauses.append("action = ?")
                params.append(action)
            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            rows = self._conn.execute(
                f"SELECT * FROM events {where} ORDER BY seq ASC", params
            ).fetchall()
            return [
                {
                    "seq": r["seq"],
                    "ts": r["ts"],
                    "site_id": r["site_id"],
                    "actor": r["actor"],
                    "action": r["action"],
                    "details": json.loads(r["details_json"]),
                }
                for r in rows
            ]

    # ---------- Emails (Primitive mock backing) ----------
    def add_email(
        self,
        *,
        site_id: str,
        direction: str,
        from_addr: str,
        to_addr: str,
        subject: str,
        body_text: str,
        body_html: str = "",
        thread_id: str | None = None,
        reply_to_id: str | None = None,
        automated: bool = True,
        email_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        eid = email_id or f"eml_{secrets.token_hex(6)}"
        tid = thread_id or f"thr_{secrets.token_hex(5)}"
        snippet = " ".join(body_text.strip().split())[:160]
        ts = utcnow_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO emails
                (id, thread_id, site_id, direction, from_addr, to_addr, subject,
                 body_text, body_html, snippet, status, automated, reply_to_id, created_at, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'completed', ?, ?, ?, ?)
                """,
                (
                    eid,
                    tid,
                    site_id,
                    direction,
                    from_addr,
                    to_addr,
                    subject,
                    body_text,
                    body_html,
                    snippet,
                    1 if automated else 0,
                    reply_to_id,
                    ts,
                    json.dumps(metadata or {}),
                ),
            )
            self._conn.commit()
            row = self.get_email(eid)

        if self._relay_enabled and not self._relay_paused and direction == "in":
            self._relay_to_live_primitive(
                site_id=site_id,
                from_addr=from_addr,
                subject=subject,
                body_text=body_text,
                body_html=body_html,
            )
        return row  # type: ignore[return-value]

    def _row_to_email(self, r: sqlite3.Row) -> dict[str, Any]:
        return {
            "seq": r["seq"],
            "id": r["id"],
            "thread_id": r["thread_id"],
            "site_id": r["site_id"],
            "direction": r["direction"],
            "from": r["from_addr"],
            "to": r["to_addr"],
            "subject": r["subject"],
            "body_text": r["body_text"],
            "body_html": r["body_html"],
            "snippet": r["snippet"],
            "status": r["status"],
            "automated": bool(r["automated"]),
            "reply_to_id": r["reply_to_id"],
            "received_at": r["created_at"],
            "created_at": r["created_at"],
            "metadata": json.loads(r["metadata_json"]),
        }

    def get_email(self, email_id: str) -> dict[str, Any] | None:
        with self._lock:
            r = self._conn.execute("SELECT * FROM emails WHERE id = ?", (email_id,)).fetchone()
            return self._row_to_email(r) if r else None

    def list_emails(
        self,
        *,
        direction: str | None = None,
        site_id: str | None = None,
        since_seq: int | None = None,
        before_seq: int | None = None,
        search: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        with self._lock:
            clauses: list[str] = []
            params: list[Any] = []
            if direction:
                clauses.append("direction = ?")
                params.append(direction)
            if site_id:
                clauses.append("site_id = ?")
                params.append(site_id)
            if since_seq is not None:
                clauses.append("seq > ?")
                params.append(since_seq)
            if before_seq is not None:
                clauses.append("seq < ?")
                params.append(before_seq)
            if search:
                like = f"%{search.lower()}%"
                clauses.append(
                    "(LOWER(from_addr) LIKE ? OR LOWER(to_addr) LIKE ? OR LOWER(subject) LIKE ? OR LOWER(body_text) LIKE ?)"
                )
                params.extend([like, like, like, like])
            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            order = "ASC" if since_seq is not None else "DESC"
            rows = self._conn.execute(
                f"SELECT * FROM emails {where} ORDER BY seq {order} LIMIT ?",
                [*params, limit],
            ).fetchall()
            return [self._row_to_email(r) for r in rows]

    def get_thread_emails(self, thread_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM emails WHERE thread_id = ? ORDER BY seq ASC", (thread_id,)
            ).fetchall()
            return [self._row_to_email(r) for r in rows]

    # ---------- Chat & User Approvals ----------
    def add_chat_message(
        self,
        *,
        site_id: str,
        sender: str,
        kind: str,
        body: str,
        metadata: dict[str, Any] | None = None,
        msg_id: str | None = None,
    ) -> dict[str, Any]:
        mid = msg_id or f"msg_{secrets.token_hex(5)}"
        ts = utcnow_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO chat_messages (id, site_id, sender, kind, body, metadata_json, ts)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (mid, site_id, sender, kind, body, json.dumps(metadata or {}), ts),
            )
            self._conn.commit()
            return {
                "id": mid,
                "site_id": site_id,
                "sender": sender,
                "kind": kind,
                "body": body,
                "metadata": metadata or {},
                "ts": ts,
            }

    def list_chat_messages(self, site_id: str | None = None, kind: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            clauses: list[str] = []
            params: list[Any] = []
            if site_id:
                clauses.append("site_id = ?")
                params.append(site_id)
            if kind:
                clauses.append("kind = ?")
                params.append(kind)
            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            rows = self._conn.execute(
                f"SELECT * FROM chat_messages {where} ORDER BY seq ASC", params
            ).fetchall()
            return [
                {
                    "seq": r["seq"],
                    "id": r["id"],
                    "site_id": r["site_id"],
                    "sender": r["sender"],
                    "kind": r["kind"],
                    "body": r["body"],
                    "metadata": json.loads(r["metadata_json"]),
                    "ts": r["ts"],
                }
                for r in rows
            ]

    # ---------- Cookie sessions ----------
    def create_session(self, site_id: str, username: str) -> str:
        tok = f"sess_{secrets.token_hex(12)}"
        with self._lock:
            self._conn.execute(
                "INSERT INTO sessions (token, site_id, username, created_at) VALUES (?, ?, ?, ?)",
                (tok, site_id, username, utcnow_iso()),
            )
            self._conn.commit()
        return tok

    def get_session(self, token: str | None, site_id: str) -> str | None:
        if not token:
            return None
        with self._lock:
            r = self._conn.execute(
                "SELECT username FROM sessions WHERE token = ? AND site_id = ?", (token, site_id)
            ).fetchone()
            return str(r["username"]) if r else None
