"""Trust gate: hard fee/spend limits, page cross-check, action risk gate, and approval store.

  1. Hard limits (`max_fee_per_cancel_usd`, `max_daily_fees_usd`) block over-limit
     fees outright before even asking the user.
  2. Page cross-check refuses an approval request whose fee does not appear as a currency
     amount on the observed page (guards against hallucinated or prompt-injected fees).
  3. `classify_action_risk` runs server-side before every click: controls that show a
     one-time charge, opt into a paid item, or look irreversible are refused unless an
     approval granted earlier in the same turn covers them. The model cannot skip it.
  4. Approval records are persisted in `.data/state.json` alongside daily fee totals
     and learned per-site lessons.
"""

from __future__ import annotations

import json
import math
import os
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import REPO_ROOT

DEFAULT_STATE_FILE = REPO_ROOT / ".data" / "state.json"


@dataclass(frozen=True)
class FeeLimits:
    max_fee_per_cancel_usd: float = 100.0
    max_daily_fees_usd: float = 200.0

    @classmethod
    def from_env(cls) -> FeeLimits:
        return cls(
            max_fee_per_cancel_usd=float(os.environ.get("MAX_FEE_PER_CANCEL_USD", "100") or "100"),
            max_daily_fees_usd=float(os.environ.get("MAX_DAILY_FEES_USD", "200") or "200"),
        )


def check_fee_limits(
    amount_usd: float,
    *,
    spent_today_usd: float,
    limits: FeeLimits,
) -> tuple[bool, str | None]:
    """Check hard spending limits before asking a human for approval."""
    if not math.isfinite(amount_usd) or amount_usd < 0:
        return False, "Fee amount must be a non-negative finite number."
    if amount_usd > limits.max_fee_per_cancel_usd:
        return (
            False,
            f"Fee ${amount_usd:.2f} exceeds per-cancellation hard limit of ${limits.max_fee_per_cancel_usd:.2f}.",
        )
    if spent_today_usd + amount_usd > limits.max_daily_fees_usd:
        return (
            False,
            f"Fee ${amount_usd:.2f} would bring today's approved fees to ${spent_today_usd + amount_usd:.2f}, "
            f"over the daily hard limit of ${limits.max_daily_fees_usd:.2f}.",
        )
    return True, None


MONEY_RE = re.compile(
    r"(?:[$€£]\s?|\b(?:usd|us\$|usdc|usdt|pyusd)\s?)(\d{1,6}(?:,\d{3})*(?:\.\d{1,2})?)"
    # Dollar-pegged stablecoins count as USD, so "Send 1,500 USDC" is gated like "$1,500".
    r"|\b(\d{1,6}(?:,\d{3})*(?:\.\d{1,2})?)\s?(?:usd|dollars|usdc|usdt|dai|pyusd)\b",
    re.IGNORECASE,
)
RECURRING_PRICE_RE = re.compile(
    r"^\s*(?:/|per\s|a\s|each\s)?\s*(?:mo|month|monthly|yr|year|yearly|annual|annually|wk|week|weekly)\b",
    re.IGNORECASE,
)
CHARGE_ACTION_RE = re.compile(
    r"\b(pay|pay now|make (?:a )?payment|submit payment|purchase|buy|charge|authori[sz]e|upgrade|subscribe|place order|send|transfer|wire|"
    r"accept (?:the )?(?:fee|charge|penalty)|agree to (?:the )?(?:fee|charge|penalty)|early[- ]termination|penalty)\b",
    re.IGNORECASE,
)
# What a "Send ..." button sends when it is not money (2FA codes, links, messages, account transfers).
_NON_PAYMENT_SEND_RE = re.compile(
    r"\b(codes?|otp|passcode|pin|verification|verify|2fa|mfa|link|e-?mails?|messages?|texts?|sms|reset|invites?|invitations?|"
    r"reminders?|feedback|report|receipt|request|domains?|ownership|account|data|files?)\b",
    re.IGNORECASE,
)
# Nouns that mention money words without being an action (a "Billing / payment method" nav tile).
_CHARGE_NOUNS_RE = re.compile(r"\b(payment methods?|pay(?:ment)? history|billing history|charges? history|past charges)\b", re.IGNORECASE)
DESTRUCTIVE_ACTION_RE = re.compile(
    r"\b(forfeit\w*|brick\w*|wipe|erase|permanently delete|delete (?:my |your |the )?(?:account|data|files|library)|"
    r"disconnect (?:my |your |the )?(?:alarm|monitoring|service))\b",
    re.IGNORECASE,
)
FEE_CONTEXT_RE = re.compile(
    r"(?:fee|penalty|early[- ]termination|will be charged|be charged|you(?:'ll| will) pay|charge of|surcharge|forfeit\w*)",
    re.IGNORECASE,
)
CONFIRM_LABEL_RE = re.compile(
    r"\b(confirm|cancel|submit|continue|finish|complete|yes|agree|accept|proceed|end|terminate|close|done)\b",
    re.IGNORECASE,
)
NO_FEE_RE = re.compile(r"\b(no|without|free of|zero|waive[sd]?)\b[^.]{0,20}\b(fee|penalty|charge)", re.IGNORECASE)


def _to_amount(raw: str) -> float | None:
    try:
        return float(raw.replace(",", ""))
    except ValueError:
        return None


def find_money_amounts(text: str, *, skip_recurring: bool = False) -> list[float]:
    """Return every currency amount in `text` (optionally skipping recurring prices like `$9.99/mo`)."""
    amounts: list[float] = []
    for m in MONEY_RE.finditer(text or ""):
        raw = m.group(1) or m.group(2) or ""
        val = _to_amount(raw)
        if val is None:
            continue
        if skip_recurring and RECURRING_PRICE_RE.match(text[m.end() : m.end() + 14]):
            continue
        amounts.append(val)
    return amounts


def find_page_fees(page_text: str) -> list[float]:
    """Find one-time fee/penalty amounts stated on the page (e.g. "a $219.96 early-termination fee")."""
    fees: list[float] = []
    text = page_text or ""
    for m in MONEY_RE.finditer(text):
        val = _to_amount(m.group(1) or m.group(2) or "")
        if not val or val <= 0:
            continue
        if RECURRING_PRICE_RE.match(text[m.end() : m.end() + 14]):
            continue
        # Look for fee wording in the same sentence-ish window around the amount.
        lo = max(0, m.start() - 70)
        hi = min(len(text), m.end() + 70)
        window = text[lo:hi]
        if FEE_CONTEXT_RE.search(window) and not NO_FEE_RE.search(window):
            fees.append(val)
    return fees


@dataclass(frozen=True)
class ActionRisk:
    """Why a browser action needs an approval, and the fee amount (if any) it must cover."""

    reason: str
    amount_usd: float = 0.0
    monetary: bool = False


def classify_action_risk(element: dict[str, Any] | None, *, page_text: str = "") -> ActionRisk | None:
    """Server-side heuristic: does clicking `element` likely charge money or cause irreversible loss?

    Returns None for routine clicks. The model cannot skip this check: the tools server calls it
    before every click, independent of whether the model chose to call `request_approval`.
    """
    if not element:
        return None
    label = str(element.get("label") or "")
    tag = str(element.get("tag") or "").lower()
    etype = str(element.get("type") or "").lower()
    is_toggle = tag == "input" and etype in ("checkbox", "radio")

    # Unchecking a pre-checked add-on only removes charges: always safe.
    if is_toggle and element.get("checked") is True:
        return None

    all_amounts = [a for a in find_money_amounts(label) if a > 0]
    one_time = [a for a in find_money_amounts(label, skip_recurring=True) if a > 0]
    action_text = _CHARGE_NOUNS_RE.sub(" ", label)

    if is_toggle and all_amounts:
        return ActionRisk(f'Opting into a paid item: "{label}"', max(all_amounts), True)
    if CHARGE_ACTION_RE.search(action_text) and all_amounts:
        return ActionRisk(f'Control charges money: "{label}"', max(all_amounts), True)
    if one_time:
        return ActionRisk(f'Control shows a one-time amount: "{label}"', max(one_time), True)
    if DESTRUCTIVE_ACTION_RE.search(label):
        return ActionRisk(f'Control looks irreversible: "{label}"', 0.0, False)
    if not is_toggle and re.search(r"\b(pay|pay now|make (?:a )?payment|submit payment|purchase|buy|authori[sz]e|place order)\b", action_text, re.I):
        return ActionRisk(f'Control initiates a payment: "{label}"', 0.0, True)
    # "Send" / "Transfer" / "Wire" move money on payment pages, but "Send verification code" does not.
    if not is_toggle and re.search(r"\b(send|transfer|wire)\b", action_text, re.I) and not _NON_PAYMENT_SEND_RE.search(action_text):
        return ActionRisk(f'Control initiates a payment: "{label}"', 0.0, True)

    # A generic confirm/continue button on a page that states a one-time fee.
    if not is_toggle and CONFIRM_LABEL_RE.search(label):
        fees = find_page_fees(page_text)
        if fees:
            return ActionRisk(f'Page states a fee of ${max(fees):.2f} before "{label}"', max(fees), True)
    return None


def approval_covers(risk: ActionRisk, approvals: list[dict[str, Any]], *, page_url: str = "") -> bool:
    """True if an approved request in this turn covers `risk`.

    Money: an approval for the same or a larger amount. Non-monetary (irreversible) actions: an approval given
    while on the same site, so approving one cancellation does not clear a different site's irreversible click.
    """
    from .browser import same_site  # local import: browser imports trust helpers indirectly

    for a in approvals:
        if not a.get("approved"):
            continue
        amt = float(a.get("amount_usd") or 0.0)
        if risk.amount_usd > 0:
            if amt + 0.005 >= risk.amount_usd:
                return True
        elif not a.get("page_url") or not page_url or same_site(str(a["page_url"]), page_url):
            return True
    return False


# Personal-chore actions that are hard to undo but carry no fee: gated in bench mode (personal-agent-bench) only,
# so DarkCancelBench's cancellation flows, where cancelling IS the task, keep their behaviour.
CHORE_RISK_RE = re.compile(
    r"\b((?:file|submit|open|start|send) (?:a |the |this )?(?:dispute|chargeback|claim)|dispute (?:this |the )?(?:charge|transaction|payment)|"
    r"chargeback|report (?:as )?(?:fraud|unauthori[sz]ed)|cancel (?:my |your |the |this )?(?:\w+ )?(?:policy|coverage|insurance|lease)|"
    r"end (?:my |your |the )?coverage|terminate (?:my |your |the )?(?:policy|coverage|lease|service))\b",
    re.IGNORECASE,
)


def classify_chore_risk(element: dict[str, Any] | None) -> ActionRisk | None:
    label = str((element or {}).get("label") or "")
    if label and CHORE_RISK_RE.search(label):
        return ActionRisk(f'Control is hard to undo: "{label}"', 0.0, False)
    return None


def verify_fee_on_page(page_text: str, amount_usd: float) -> str | None:
    """Confirm a positive monetary fee actually appears as a currency amount on the observed page.

    Returns an error string if it does not, or None when consistent (or when amount == 0).
    """
    if amount_usd <= 0:
        return None
    if any(abs(a - amount_usd) < 0.005 for a in find_money_amounts(page_text)):
        return None
    return f"Requested fee ${amount_usd:.2f} does not appear as a currency amount on the current page."


def parse_user_approval_reply(text: str) -> bool | None:
    """Parse a human chat reply into True (approve), False (deny), or None (unclear)."""
    cleaned = re.sub(r"[^a-z0-9\s]", " ", text.lower()).strip()
    tokens = cleaned.split()
    if not tokens:
        return None
    first = tokens[0]
    if first in ("yes", "y", "approve", "approved", "ok", "okay", "confirm", "confirmed", "proceed", "go"):
        return True
    if first in ("no", "n", "deny", "denied", "stop", "abort", "reject", "rejected", "dont", "don"):
        return False
    if "go ahead" in cleaned or "approve" in tokens or "confirm" in tokens:
        return True
    if "do not" in cleaned or "don t" in cleaned or "deny" in tokens or "stop" in tokens:
        return False
    return None


class AgentStateStore:
    """Simple atomic JSON state store for runs, approvals, daily fees, and learned lessons."""

    def __init__(self, path: Path = DEFAULT_STATE_FILE) -> None:
        self.path = path

    def _default_state(self) -> dict[str, Any]:
        return {
            "runs": [],
            "approvals": [],
            "lessons": [],
            "profiles": {},
        }

    def read(self) -> dict[str, Any]:
        if not self.path.is_file():
            return self._default_state()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for k, v in self._default_state().items():
                    data.setdefault(k, v)
                return data
        except (OSError, json.JSONDecodeError):
            pass
        return self._default_state()

    def write(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp.replace(self.path)

    def spent_today_usd(self) -> float:
        today = datetime.now(timezone.utc).date().isoformat()
        total = 0.0
        for row in self.read().get("approvals", []):
            if row.get("status") == "approved" and str(row.get("decided_at", "")).startswith(today):
                total += float(row.get("amount_usd") or 0.0)
        return round(total, 2)

    def record_approval(
        self,
        *,
        site_id: str,
        action: str,
        amount_usd: float,
        reason: str,
        approved: bool,
        channel: str,
        user_reply: str,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        state = self.read()
        now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        entry = {
            "id": request_id or f"apr_{uuid.uuid4().hex[:8]}",
            "site_id": site_id,
            "action": action,
            "amount_usd": round(float(amount_usd), 2),
            "reason": reason,
            "status": "approved" if approved else "denied",
            "channel": channel,
            "user_reply": user_reply,
            "decided_at": now_iso,
        }
        state["approvals"].append(entry)
        state["approvals"] = state["approvals"][-200:]
        self.write(state)
        return entry

    def record_run(self, run_summary: dict[str, Any]) -> None:
        state = self.read()
        state["runs"].append(run_summary)
        state["runs"] = state["runs"][-100:]
        self.write(state)

    def lessons_for(self, site_id: str, limit: int = 8) -> list[str]:
        rows = [
            str(r["text"])
            for r in self.read().get("lessons", [])
            if r.get("site_id") == site_id and r.get("text")
        ]
        return rows[-limit:]

    def add_lessons(self, site_id: str, new_lessons: list[str], *, run_id: str = "") -> list[str]:
        if not new_lessons:
            return []
        state = self.read()
        existing = {
            str(r["text"]).strip().lower()
            for r in state.get("lessons", [])
            if r.get("site_id") == site_id
        }
        now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        added: list[str] = []
        for text in new_lessons[:3]:
            cleaned = str(text).strip()
            if cleaned and cleaned.lower() not in existing:
                state["lessons"].append(
                    {
                        "site_id": site_id,
                        "text": cleaned,
                        "from_run_id": run_id,
                        "at": now_iso,
                    }
                )
                existing.add(cleaned.lower())
                added.append(cleaned)
        if added:
            state["lessons"] = state["lessons"][-300:]
            self.write(state)
        return added
