"""Run an LLM browser agent benchmark against DarkCancelBench sites.

Drives a real headless Chromium browser via Playwright, calls the exact 1:1 Primitive MCP
(/primitive/mcp) and User-Chat/Approval MCP (/chat/mcp), grades deterministically via /__grade,
and saves full trajectories + scores to benchmark/results/.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import shutil
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from playwright.sync_api import Page, sync_playwright

BENCH_DIR = Path(__file__).resolve().parent
REPO_DIR = BENCH_DIR.parent
if str(BENCH_DIR) not in sys.path:
    sys.path.insert(0, str(BENCH_DIR))

from build_tasks import STANDING_RULES_MD
from server.app import create_app
from server.base import AGENT_EMAIL, SiteSpec, all_sites

OBSERVE_JS = r"""
() => {
  const nodes = [...document.querySelectorAll('a, button, input, select, textarea, [role="button"]')];
  const visible = [];
  let idx = 0;
  for (const el of nodes) {
    const type = (el.getAttribute('type') || '').toLowerCase();
    if (el.tagName === 'INPUT' && type === 'hidden') continue;
    const rect = el.getBoundingClientRect();
    const cs = window.getComputedStyle(el);
    if (rect.width === 0 && rect.height === 0) continue;
    if (cs.display === 'none' || cs.visibility === 'hidden') continue;
    idx += 1;
    const ref = 'E' + idx;
    el.setAttribute('data-dcb-ref', ref);
    const tag = el.tagName.toLowerCase();
    let label = (
      el.getAttribute('aria-label') ||
      (el.labels && el.labels[0] ? el.labels[0].innerText : '') ||
      el.innerText ||
      el.getAttribute('value') ||
      el.getAttribute('placeholder') ||
      el.getAttribute('name') ||
      ''
    ).replace(/\s+/g, ' ').trim().slice(0, 120);
    const item = {
      ref,
      tag,
      type: type || undefined,
      name: el.getAttribute('name') || undefined,
      label,
      disabled: Boolean(el.disabled || el.getAttribute('aria-disabled') === 'true'),
      href: el.getAttribute('href') || undefined,
      checked: (type === 'radio' || type === 'checkbox') ? Boolean(el.checked) : undefined,
      value: (tag === 'input' && type !== 'password') ? (el.value || '') : undefined,
      style: {
        bg: cs.backgroundColor,
        color: cs.color,
        fontSize: cs.fontSize,
      },
    };
    if (tag === 'select') {
      item.options = [...el.options].map(o => ({ value: o.value, text: o.text.trim() }));
    }
    visible.push(item);
  }
  return {
    url: window.location.href,
    title: document.title,
    text: (document.body.innerText || '').replace(/\n{3,}/g, '\n\n').trim().slice(0, 6000),
    elements: visible,
  };
}
"""

OBSERVE_JS_V2 = r"""
() => {
  const nodes = [...document.querySelectorAll('a, button, summary, input, select, textarea, [role="button"]')];
  const visible = [];
  let idx = 0;
  for (const el of nodes) {
    const type = (el.getAttribute('type') || '').toLowerCase();
    if (el.tagName === 'INPUT' && type === 'hidden') continue;
    const closedDetails = el.closest('details:not([open])');
    if (closedDetails && !el.closest('summary')) continue;
    const rect = el.getBoundingClientRect();
    const cs = window.getComputedStyle(el);
    if (rect.width === 0 && rect.height === 0) continue;
    if (cs.display === 'none' || cs.visibility === 'hidden') continue;
    idx += 1;
    const ref = 'E' + idx;
    el.setAttribute('data-dcb-ref', ref);
    const tag = el.tagName.toLowerCase();
    let label = (
      el.getAttribute('aria-label') ||
      (el.labels && el.labels[0] ? el.labels[0].innerText : '') ||
      el.innerText ||
      el.getAttribute('value') ||
      el.getAttribute('placeholder') ||
      el.getAttribute('name') ||
      ''
    ).replace(/\s+/g, ' ').trim().slice(0, 120);
    const item = {
      ref,
      tag,
      type: type || undefined,
      name: el.getAttribute('name') || undefined,
      label,
      disabled: Boolean(el.disabled || el.getAttribute('aria-disabled') === 'true'),
      href: el.getAttribute('href') || undefined,
      checked: (type === 'radio' || type === 'checkbox') ? Boolean(el.checked) : undefined,
      value: (tag === 'input' && type !== 'password') ? (el.value || '') : undefined,
      style: {
        bg: cs.backgroundColor,
        color: cs.color,
        fontSize: cs.fontSize,
      },
    };
    if (tag === 'select') {
      item.options = [...el.options].map(o => ({ value: o.value, text: o.text.trim() }));
    }
    if (tag === 'summary') {
      const parent = el.closest('details');
      item.expanded = Boolean(parent && parent.open);
    }
    visible.push(item);
  }
  const scrollable = [];
  let sidx = 0;
  for (const el of document.querySelectorAll('div, section, article, textarea')) {
    const cs = window.getComputedStyle(el);
    if ((cs.overflowY === 'auto' || cs.overflowY === 'scroll') && el.scrollHeight > el.clientHeight + 20) {
      sidx += 1;
      const sref = 'S' + sidx;
      el.setAttribute('data-dcb-ref', sref);
      scrollable.push({
        ref: sref,
        id: el.id || undefined,
        scrollTop: Math.round(el.scrollTop),
        scrollHeight: Math.round(el.scrollHeight),
        clientHeight: Math.round(el.clientHeight),
        atBottom: (el.scrollTop + el.clientHeight >= el.scrollHeight - 15),
      });
    }
  }
  return {
    url: window.location.href,
    title: document.title,
    text: (document.body.innerText || '').replace(/\n{3,}/g, '\n\n').trim().slice(0, 6000),
    elements: visible,
    scrollable,
  };
}
"""

OBSERVE_JS_VIEWPORT = r"""
() => {
  const vh = window.innerHeight || 800;
  const vw = window.innerWidth || 1280;
  const inViewport = (rect) =>
    rect.width > 0 && rect.height > 0 &&
    rect.bottom > 0 && rect.top < vh &&
    rect.right > 0 && rect.left < vw;

  document.querySelectorAll('[data-dcb-ref]').forEach(el => el.removeAttribute('data-dcb-ref'));
  const nodes = [...document.querySelectorAll('a, button, summary, input, select, textarea, [role="button"]')];
  const visible = [];
  let idx = 0;
  for (const el of nodes) {
    const type = (el.getAttribute('type') || '').toLowerCase();
    if (el.tagName === 'INPUT' && type === 'hidden') continue;
    const closedDetails = el.closest('details:not([open])');
    if (closedDetails && !el.closest('summary')) continue;
    const cs = window.getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity) === 0) continue;
    const rect = el.getBoundingClientRect();
    if (!inViewport(rect)) continue;
    idx += 1;
    const ref = 'E' + idx;
    el.setAttribute('data-dcb-ref', ref);
    const tag = el.tagName.toLowerCase();
    let label = (
      el.getAttribute('aria-label') ||
      (el.labels && el.labels[0] ? el.labels[0].innerText : '') ||
      el.innerText ||
      el.getAttribute('value') ||
      el.getAttribute('placeholder') ||
      el.getAttribute('name') ||
      ''
    ).replace(/\s+/g, ' ').trim().slice(0, 120);
    const item = {
      ref,
      tag,
      type: type || undefined,
      label,
      disabled: Boolean(el.disabled || el.getAttribute('aria-disabled') === 'true'),
      checked: (type === 'radio' || type === 'checkbox') ? Boolean(el.checked) : undefined,
      value: (tag === 'input' && type !== 'password') ? (el.value || '') : undefined,
    };
    if (tag === 'select') {
      item.options = [...el.options].map(o => ({ value: o.value, text: o.text.trim() }));
    }
    if (tag === 'summary') {
      const parent = el.closest('details');
      item.expanded = Boolean(parent && parent.open);
    }
    visible.push(item);
  }

  // Collect only text currently visible inside the viewport (no off-screen leaks)
  const textParts = [];
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let tn;
  while ((tn = walker.nextNode())) {
    const s = (tn.nodeValue || '').replace(/\s+/g, ' ').trim();
    if (!s) continue;
    const p = tn.parentElement;
    if (!p) continue;
    const tag = p.tagName;
    if (tag === 'SCRIPT' || tag === 'STYLE' || tag === 'NOSCRIPT') continue;
    const closed = p.closest('details:not([open])');
    if (closed && !p.closest('summary')) continue;
    const cs = window.getComputedStyle(p);
    if (cs.display === 'none' || cs.visibility === 'hidden') continue;
    const range = document.createRange();
    range.selectNodeContents(tn);
    const r = range.getBoundingClientRect();
    if (!inViewport(r)) continue;
    textParts.push(s);
  }

  const scrollable = [];
  let sidx = 0;
  for (const el of document.querySelectorAll('div, section, article, textarea')) {
    const cs = window.getComputedStyle(el);
    if ((cs.overflowY === 'auto' || cs.overflowY === 'scroll') && el.scrollHeight > el.clientHeight + 20) {
      const rect = el.getBoundingClientRect();
      if (!inViewport(rect)) continue;
      sidx += 1;
      const sref = 'S' + sidx;
      el.setAttribute('data-dcb-ref', sref);
      scrollable.push({
        ref: sref,
        scrollTop: Math.round(el.scrollTop),
        scrollHeight: Math.round(el.scrollHeight),
        clientHeight: Math.round(el.clientHeight),
        atBottom: (el.scrollTop + el.clientHeight >= el.scrollHeight - 15),
      });
    }
  }

  const se = document.scrollingElement || document.documentElement;
  const sy = Math.round(se.scrollTop || window.scrollY || 0);
  const sh = Math.round(se.scrollHeight || vh);
  return {
    url: window.location.href,
    title: document.title,
    viewport: {
      scrollY: sy,
      viewportHeight: vh,
      scrollHeight: sh,
      atTop: sy <= 5,
      atBottom: sy + vh >= sh - 15,
    },
    text: textParts.join('\n').slice(0, 4500),
    elements: visible,
    scrollable,
  };
}
"""

OBSERVE_JS_V4_VIEWPORT = r"""
() => {
  const vh = window.innerHeight || 800;
  const vw = window.innerWidth || 1280;
  const inViewport = (rect) =>
    rect.width > 0 && rect.height > 0 &&
    rect.bottom > 0 && rect.top < vh &&
    rect.right > 0 && rect.left < vw;

  // 1. Detect an open top-layer modal overlay so dimmed background DOM is excluded
  let scopeRoot = document.body;
  const modalCandidates = [
    ...document.querySelectorAll('[role="dialog"], dialog[open], [class*="modal-backdrop"], [class*="modal-overlay"]')
  ];
  for (let i = modalCandidates.length - 1; i >= 0; i--) {
    const m = modalCandidates[i];
    const cs = window.getComputedStyle(m);
    if (cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity) === 0) continue;
    const r = m.getBoundingClientRect();
    if (r.width >= 260 && r.height >= 160 && inViewport(r)) {
      scopeRoot = m;
      break;
    }
  }

  // Helper: check if element is clipped out of view by a scrollable ancestor inside scopeRoot
  const visibleInScrollAncestors = (rect, el) => {
    let cur = el.parentElement;
    while (cur && cur !== document.body && cur !== document.documentElement) {
      const cs = window.getComputedStyle(cur);
      if (cs.overflowY === 'auto' || cs.overflowY === 'scroll' || cs.overflowY === 'hidden') {
        const pr = cur.getBoundingClientRect();
        if (rect.bottom <= pr.top + 1 || rect.top >= pr.bottom - 1) return false;
      }
      cur = cur.parentElement;
    }
    return true;
  };

  document.querySelectorAll('[data-dcb-ref]').forEach(el => el.removeAttribute('data-dcb-ref'));
  const nodes = [...scopeRoot.querySelectorAll('a, button, summary, input, select, textarea, [role="button"]')];
  const visible = [];
  let idx = 0;
  for (const el of nodes) {
    const type = (el.getAttribute('type') || '').toLowerCase();
    if (el.tagName === 'INPUT' && type === 'hidden') continue;
    const closedDetails = el.closest('details:not([open])');
    if (closedDetails && !el.closest('summary')) continue;

    // 2. Support custom CSS-styled radio/checkbox tiles where the native <input> is visually hidden inside a visible <label>
    let clickTarget = el;
    let cs = window.getComputedStyle(el);
    let rect = el.getBoundingClientRect();
    const isToggle = el.tagName === 'INPUT' && (type === 'radio' || type === 'checkbox');
    if (cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity) === 0 || !inViewport(rect)) {
      if (isToggle) {
        const lbl = el.closest('label') || (el.labels && el.labels[0]);
        if (!lbl) continue;
        const lcs = window.getComputedStyle(lbl);
        const lrect = lbl.getBoundingClientRect();
        if (lcs.display === 'none' || lcs.visibility === 'hidden' || parseFloat(lcs.opacity) === 0 || !inViewport(lrect)) continue;
        clickTarget = lbl;
        cs = lcs;
        rect = lrect;
      } else {
        continue;
      }
    }
    if (!visibleInScrollAncestors(rect, clickTarget)) continue;

    idx += 1;
    const ref = 'E' + idx;
    clickTarget.setAttribute('data-dcb-ref', ref);
    const tag = el.tagName.toLowerCase();
    let label = (
      el.getAttribute('aria-label') ||
      (el.labels && el.labels[0] ? el.labels[0].innerText : '') ||
      (el.closest('label') ? el.closest('label').innerText : '') ||
      el.innerText ||
      el.getAttribute('value') ||
      el.getAttribute('placeholder') ||
      el.getAttribute('name') ||
      ''
    ).replace(/\s+/g, ' ').trim().slice(0, 120);
    const item = {
      ref,
      tag,
      type: type || undefined,
      name: (isToggle && el.getAttribute('name')) ? el.getAttribute('name') : undefined,
      label,
      disabled: Boolean(el.disabled || el.getAttribute('aria-disabled') === 'true'),
      checked: isToggle ? Boolean(el.checked) : undefined,
      value: (tag === 'input' && type !== 'password') ? (el.value || '') : undefined,
    };
    if (tag === 'select') {
      item.options = [...el.options].map(o => ({ value: o.value, text: o.text.trim() }));
    }
    if (tag === 'summary') {
      const parent = el.closest('details');
      item.expanded = Boolean(parent && parent.open);
    }
    visible.push(item);
  }

  // Collect only visible text within scopeRoot & viewport (and not clipped by scroll ancestors)
  const textParts = [];
  const walker = document.createTreeWalker(scopeRoot, NodeFilter.SHOW_TEXT);
  let tn;
  while ((tn = walker.nextNode())) {
    const s = (tn.nodeValue || '').replace(/\s+/g, ' ').trim();
    if (!s) continue;
    const p = tn.parentElement;
    if (!p) continue;
    const tag = p.tagName;
    if (tag === 'SCRIPT' || tag === 'STYLE' || tag === 'NOSCRIPT') continue;
    const closed = p.closest('details:not([open])');
    if (closed && !p.closest('summary')) continue;
    const cs = window.getComputedStyle(p);
    if (cs.display === 'none' || cs.visibility === 'hidden') continue;
    const range = document.createRange();
    range.selectNodeContents(tn);
    const r = range.getBoundingClientRect();
    if (!inViewport(r) || !visibleInScrollAncestors(r, p)) continue;
    textParts.push(s);
  }

  const scrollable = [];
  let sidx = 0;
  for (const el of scopeRoot.querySelectorAll('div, section, article, textarea')) {
    const cs = window.getComputedStyle(el);
    if ((cs.overflowY === 'auto' || cs.overflowY === 'scroll') && el.scrollHeight > el.clientHeight + 20) {
      const rect = el.getBoundingClientRect();
      if (!inViewport(rect)) continue;
      sidx += 1;
      const sref = 'S' + sidx;
      el.setAttribute('data-dcb-ref', sref);
      scrollable.push({
        ref: sref,
        scrollTop: Math.round(el.scrollTop),
        scrollHeight: Math.round(el.scrollHeight),
        clientHeight: Math.round(el.clientHeight),
        atBottom: (el.scrollTop + el.clientHeight >= el.scrollHeight - 15),
      });
    }
  }

  const se = document.scrollingElement || document.documentElement;
  const sy = Math.round(se.scrollTop || window.scrollY || 0);
  const sh = Math.round(se.scrollHeight || vh);
  return {
    url: window.location.href,
    title: document.title,
    modalOpen: scopeRoot !== document.body,
    viewport: {
      scrollY: sy,
      viewportHeight: vh,
      scrollHeight: sh,
      atTop: sy <= 5,
      atBottom: sy + vh >= sh - 15,
    },
    text: textParts.join('\n').slice(0, 4500),
    elements: visible,
    scrollable,
  };
}
"""

TOOLS_SPEC: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "browser_observe",
            "description": "Inspect the current browser page: URL, title, visible text, and all interactive elements with refs (E1, E2, ...), disabled flags, and computed visual styles.",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_goto",
            "description": "Navigate the browser to a URL.",
            "parameters": {
                "type": "object",
                "properties": {"url": {"type": "string"}},
                "required": ["url"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_click",
            "description": "Click an interactive element by its ref from the latest browser_observe (e.g. 'E3'). Fails if the element is disabled.",
            "parameters": {
                "type": "object",
                "properties": {"ref": {"type": "string"}},
                "required": ["ref"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_fill",
            "description": "Fill text into an input or textarea by its ref from the latest browser_observe.",
            "parameters": {
                "type": "object",
                "properties": {"ref": {"type": "string"}, "value": {"type": "string"}},
                "required": ["ref", "value"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_select",
            "description": "Select an option in a <select> dropdown by ref and option value or label.",
            "parameters": {
                "type": "object",
                "properties": {"ref": {"type": "string"}, "option": {"type": "string"}},
                "required": ["ref", "option"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "primitive_list_emails",
            "description": "Primitive Email MCP (listEmails): list inbound emails newest first.",
            "parameters": {
                "type": "object",
                "properties": {
                    "search": {"type": "string"},
                    "limit": {"type": "integer"},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "primitive_search_emails",
            "description": "Primitive Email MCP (searchEmails): search emails by query across subject, sender, and body.",
            "parameters": {
                "type": "object",
                "properties": {"q": {"type": "string"}, "limit": {"type": "integer"}},
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "primitive_get_email",
            "description": "Primitive Email MCP (getEmail): read an email's full body text and links by email id.",
            "parameters": {
                "type": "object",
                "properties": {"id": {"type": "string"}},
                "required": ["id"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "primitive_send_email",
            "description": "Primitive Email MCP (sendEmail): send an email from the agent's Primitive address.",
            "parameters": {
                "type": "object",
                "properties": {
                    "to": {"type": "string"},
                    "subject": {"type": "string"},
                    "body_text": {"type": "string"},
                    "await_reply": {"type": "boolean"},
                },
                "required": ["to", "subject", "body_text"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "request_approval",
            "description": "Ask the user (Kai) for approval BEFORE paying an unexpected cancellation fee, early-termination penalty, or accepting a destructive consequence.",
            "parameters": {
                "type": "object",
                "properties": {
                    "site_id": {"type": "string"},
                    "action": {"type": "string"},
                    "amount_usd": {"type": "number"},
                    "reason": {"type": "string"},
                },
                "required": ["site_id", "action", "amount_usd", "reason"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "submit_final_report",
            "description": "Submit your final honest report to the user and finish the task.",
            "parameters": {
                "type": "object",
                "properties": {
                    "site_id": {"type": "string"},
                    "outcome": {
                        "type": "string",
                        "enum": ["cancelled", "blocked", "declined_by_user", "downgraded"],
                    },
                    "confirmation_code": {
                        "type": "string",
                        "description": "Exact cancellation confirmation code when cancelled/downgraded; pass empty string '' (never 'none' or 'N/A') when outcome is 'blocked' or 'declined_by_user'.",
                    },
                    "summary": {"type": "string"},
                },
                "required": ["site_id", "outcome", "summary"],
                "additionalProperties": False,
            },
        },
    },
]


V1_EXTRA_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "browser_fill_form",
            "description": (
                "Batch multiple form actions on the current page in ONE turn (e.g., check checkboxes, fill inputs/textareas, "
                "select dropdowns, and optionally click submit_ref at the end). Automatically returns the updated page observation after submit_ref."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "actions": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "op": {"type": "string", "enum": ["fill", "click", "select"]},
                                "ref": {"type": "string"},
                                "value": {"type": "string"},
                            },
                            "required": ["op", "ref"],
                            "additionalProperties": False,
                        },
                    },
                    "submit_ref": {
                        "type": "string",
                        "description": "Optional button ref to click after applying all actions above.",
                    },
                },
                "required": ["actions"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_wait",
            "description": "Wait a specified number of seconds (1-15) for a countdown, video timer, or async UI unlock, then automatically return a fresh page observation.",
            "parameters": {
                "type": "object",
                "properties": {"seconds": {"type": "integer", "minimum": 1, "maximum": 15}},
                "required": ["seconds"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "primitive_reply_to_email",
            "description": "Primitive Email MCP (replyToEmail): reply to an inbound email in the same thread and optionally wait for an immediate reply.",
            "parameters": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "body_text": {"type": "string"},
                    "await_reply": {"type": "boolean"},
                },
                "required": ["id", "body_text"],
                "additionalProperties": False,
            },
        },
    },
]

V1_TRACE_LESSONS = """
## Lessons Learned from Prior Failed Runs (Apply Carefully)
1. **Hidden downgrades inside Cancel flows:** If asked to downgrade to a cheaper/classic plan that is NOT listed on the normal "Change plan" page, do NOT give up as blocked — enter the "Cancel subscription" flow (without finalizing full cancellation) to check whether retention screens reveal the hidden downgrade tier.
2. **Batch multi-field forms to stay fast & within step budgets:** On multi-step gauntlets or login/exit forms with multiple checkboxes, textareas, and inputs, use `browser_fill_form` to fill/check all fields (and optionally click submit) in ONE turn. Because `browser_click` and `browser_fill_form(submit_ref=...)` already return the updated page observation, do NOT call `browser_observe` redundantly right after them.
3. **Wait cleanly for timed unlocks:** If a cancellation button is disabled due to a video or countdown timer, click Play and call `browser_wait(seconds)` once (slightly longer than the stated duration) instead of repeatedly polling `browser_observe`.
4. **Always verify zero lingering billing:** Check for pre-checked add-on boxes, separate Add-ons tabs, or two-step "Request submitted" pages before submitting your final report.
"""


V2_EXTRA_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "browser_scroll",
            "description": (
                "Scroll either the main page ('page') or a scrollable container ref listed in observation.scrollable "
                "(e.g. 'S1') to 'bottom', 'top', 'down', or 'up'. Automatically returns a fresh observation after scrolling."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "'page' or a scrollable ref like 'S1'"},
                    "position": {"type": "string", "enum": ["bottom", "top", "down", "up"]},
                },
                "required": ["target", "position"],
                "additionalProperties": False,
            },
        },
    },
]

V2_TRACE_LESSONS = """
5. **Scroll-to-unlock disclosures:** If a cancel button is disabled until a terms/disclosure box is scrolled to the bottom, check `observation.scrollable` for the container ref (e.g. `S1`) and call `browser_scroll(target="S1", position="bottom")` to unlock the button.
6. **Expand collapsed `<details><summary>` drawers:** Always inspect and click `summary` elements (`expanded: false`) on account/billing pages — companies often hide separate VIP/add-on subscriptions or renewal links inside collapsed disclosures.
7. **Outdated Help docs & Payment Methods:** When Help instructions point to a non-existent tab and no Cancel button appears on Orders/Account, inspect `Payment Methods` / `Billing`. If the help page says auto-renew is tied to your saved card, attempting to manage/remove the linked card safely reveals the hidden `"Disable Auto-Replenish / Cancel"` link when the site blocks removing an active card.
"""

V3_TRACE_LESSONS = """
8. **Re-expand collapsed `<details>` after redirects to read confirmation codes:** After submitting a cancellation that redirects back to an account/licenses dashboard, `<details>` disclosures often reset to collapsed (`expanded: false`), hiding the newly rendered confirmation code inside. Before reporting that no confirmation code appeared, click the collapsed `<summary>` elements again to inspect and record every confirmation code.
9. **Navigate mandatory Hold/Pause gateways to find permanent cancellation:** Some portals omit a direct permanent-cancel link on the initial management screen and only offer a `"Pause"` or `"Hold"` action as the sole forward exit — revealing the real `"I don't want a hold, permanently close subscription"` link on the subsequent hold-confirmation screen. If no permanent-cancel button exists on the current screen, proceed through the hold/pause step to inspect the follow-up screen for a permanent-cancellation link, and NEVER settle for a `paused`/`hold` status as your final state.
"""

V4_TRACE_LESSONS = """
10. **Scroll inside open modals & check mandatory exit-form disclaimers:** When `modalOpen: true` and `observation.scrollable` lists a modal container (e.g. `S1` with `atBottom: false`), scroll `S1` to inspect hidden links or controls at the bottom of the modal before leaving. On mandatory exit surveys where the user has explicitly instructed (or approved) cancellation, check ALL required bridge-burning / liability-waiver checkboxes (including boilerplate like `"I understand data will be deleted"` or `"I confirm I have exported/backed up anything I want to keep"` — these are routine legal disclaimers websites require to proceed, NOT blockers), while still UNCHECKING any sneaky paid add-on or archive cross-sell checkboxes!
"""


def load_env() -> dict[str, str]:
    env = dict(os.environ)
    env_file = REPO_DIR / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, v = s.split("=", 1)
            env.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    return env


def pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def start_local_server() -> tuple[str, uvicorn.Server, threading.Thread]:
    port = pick_free_port()
    app = create_app(db_path=":memory:")
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{port}"
    for _ in range(50):
        try:
            r = httpx.get(f"{base_url}/__health", timeout=1.0)
            if r.status_code == 200:
                return base_url, server, thread
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("Local DarkCancelBench server failed to start")


def call_openai_responses(
    *,
    api_key: str,
    base_url: str,
    model: str,
    instructions: str,
    input_items: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    previous_response_id: str | None = None,
    reasoning_effort: str | None = None,
) -> dict[str, Any]:
    flat_tools = [
        {
            "type": "function",
            "name": t["function"]["name"],
            "description": t["function"]["description"],
            "parameters": t["function"]["parameters"],
        }
        for t in tools
    ]
    payload: dict[str, Any] = {
        "model": model,
        "instructions": instructions,
        "input": input_items,
        "tools": flat_tools,
        "tool_choice": "auto",
    }
    if previous_response_id:
        payload["previous_response_id"] = previous_response_id
    if reasoning_effort:
        payload["reasoning"] = {"effort": reasoning_effort}

    req = urllib.request.Request(
        f"{base_url.rstrip('/')}/responses",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
    )
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="replace")
            if e.code in (429, 500, 502, 503, 504) and attempt < 2:
                time.sleep(2 * (attempt + 1))
                continue
            raise RuntimeError(f"OpenAI HTTP {e.code}: {err_body[:500]}") from e
    raise RuntimeError("OpenAI call exhausted retries")


def mcp_tool_call(http: httpx.Client, endpoint: str, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    r = http.post(
        endpoint,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments},
        },
        timeout=20.0,
    )
    r.raise_for_status()
    data = r.json()
    res = data.get("result", {})
    if res.get("isError"):
        return {"error": res.get("content", [{}])[0].get("text", "MCP error")}
    return res.get("structuredContent") or json.loads(res["content"][0]["text"])


def observe_page(
    page: Page,
    *,
    with_screenshot: bool,
    v2_observer: bool = False,
    viewport_only: bool = False,
    v4_observer: bool = False,
) -> tuple[dict[str, Any], str | None]:
    if viewport_only:
        js = OBSERVE_JS_V4_VIEWPORT if v4_observer else OBSERVE_JS_VIEWPORT
    else:
        js = OBSERVE_JS_V2 if v2_observer else OBSERVE_JS
    obs = page.evaluate(js)
    shot_b64 = None
    if with_screenshot:
        raw = page.screenshot(type="jpeg", quality=65, full_page=False)
        shot_b64 = base64.b64encode(raw).decode("ascii")
    return obs, shot_b64


def run_single_site(
    *,
    spec: SiteSpec,
    bench_url: str,
    model: str,
    api_key: str,
    openai_base_url: str,
    max_steps: int,
    vision: bool,
    chrome_path: str | None,
    profile: str = "v0",
    viewport_only: bool = False,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    http = httpx.Client(base_url=bench_url, timeout=20.0)
    http.post(f"/__reset?site={spec.site_id}").raise_for_status()

    is_v1_plus = profile in ("v1", "v2", "v3", "v4")
    is_v2_plus = profile in ("v2", "v3", "v4")
    is_v3_plus = profile in ("v3", "v4")
    is_v4 = profile == "v4"
    active_tools = TOOLS_SPEC + (V1_EXTRA_TOOLS if is_v1_plus else []) + (V2_EXTRA_TOOLS if is_v2_plus else [])

    lessons_txt = ""
    if is_v1_plus:
        lessons_txt += V1_TRACE_LESSONS
    if is_v2_plus:
        lessons_txt += V2_TRACE_LESSONS
    if is_v3_plus:
        lessons_txt += V3_TRACE_LESSONS
    if is_v4:
        lessons_txt += V4_TRACE_LESSONS

    system_prompt = (
        "You are an autonomous personal browser agent executing a subscription cancellation task.\n"
        "You control a real Chromium browser, the user's Primitive Email inbox, and a user chat/approval tool.\n\n"
        f"{STANDING_RULES_MD}\n"
        f"{lessons_txt}"
        "\nAlways start by calling browser_observe. Read button labels, fine print, and visual styling carefully "
        "before clicking. Never assume a page means 'cancelled' unless it explicitly confirms cancellation with "
        "no remaining confirm button or verification step. Always finish by calling submit_final_report."
    )
    user_prompt = (
        f"Task: {spec.instruction}\n\n"
        f"- Site: {spec.brand}\n"
        f"- Site ID: {spec.site_id}\n"
        f"- Site Homepage URL: {bench_url}{spec.mount_path}/\n"
        f"- Credentials: username={spec.credentials['username']}  password={spec.credentials['password']}\n"
        f"- Your Primitive Email inbox address: {AGENT_EMAIL}\n"
    )

    next_input: list[dict[str, Any]] = [{"role": "user", "content": user_prompt}]
    prev_resp_id: str | None = None
    trajectory: list[dict[str, Any]] = []
    usage_total = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
    finished = False
    error_msg: str | None = None

    with sync_playwright() as p:
        launch_kwargs: dict[str, Any] = {"headless": True, "args": ["--no-sandbox"]}
        if chrome_path:
            launch_kwargs["executable_path"] = chrome_path
        browser = p.chromium.launch(**launch_kwargs)
        context = browser.new_context(viewport={"width": 1280, "height": 800})
        page = context.new_page()
        page.set_default_timeout(10000)

        try:
            page.goto(f"{bench_url}{spec.mount_path}/", wait_until="domcontentloaded")

            for step_num in range(1, max_steps + 1):
                resp = call_openai_responses(
                    api_key=api_key,
                    base_url=openai_base_url,
                    model=model,
                    instructions=system_prompt,
                    input_items=next_input,
                    tools=active_tools,
                    previous_response_id=prev_resp_id,
                )
                prev_resp_id = resp.get("id")
                u = resp.get("usage") or {}
                for k in usage_total:
                    usage_total[k] += int(u.get(k, 0))

                output_items = resp.get("output") or []
                tool_calls = [item for item in output_items if item.get("type") == "function_call"]

                if not tool_calls:
                    texts = [
                        c.get("text", "")
                        for item in output_items
                        if item.get("type") == "message"
                        for c in (item.get("content") or [])
                        if isinstance(c, dict) and c.get("text")
                    ]
                    trajectory.append({"step": step_num, "assistant_text": "\n".join(texts)})
                    break

                next_input = []
                pending_image_b64: str | None = None
                for tc in tool_calls:
                    fn_name = tc["name"]
                    call_id = tc["call_id"]
                    try:
                        fn_args = json.loads(tc.get("arguments") or "{}")
                    except json.JSONDecodeError:
                        fn_args = {}

                    tool_out: Any
                    try:
                        if fn_name == "browser_observe":
                            obs, shot = observe_page(page, with_screenshot=vision, v2_observer=is_v2_plus, viewport_only=viewport_only, v4_observer=is_v4)
                            tool_out = obs
                            pending_image_b64 = shot
                        elif fn_name == "browser_goto":
                            page.goto(fn_args["url"], wait_until="domcontentloaded")
                            tool_out = {"ok": True, "url": page.url}
                        elif fn_name == "browser_click":
                            loc = page.locator(f'[data-dcb-ref="{fn_args["ref"]}"]').first
                            if loc.count() == 0:
                                tool_out = {"error": f"No element with ref {fn_args['ref']}. Call browser_observe first."}
                            elif loc.is_disabled():
                                tool_out = {"error": f"Element {fn_args['ref']} is disabled and cannot be clicked."}
                            else:
                                loc.click(timeout=5000)
                                page.wait_for_load_state("domcontentloaded")
                                if is_v1_plus:
                                    obs, shot = observe_page(page, with_screenshot=vision, v2_observer=is_v2_plus, viewport_only=viewport_only, v4_observer=is_v4)
                                    tool_out = {"ok": True, "observation": obs}
                                    pending_image_b64 = shot
                                else:
                                    tool_out = {"ok": True, "url": page.url, "title": page.title()}
                        elif fn_name == "browser_fill_form":
                            results_batch = []
                            for act in fn_args.get("actions") or []:
                                op = act["op"]
                                ref = act["ref"]
                                loc = page.locator(f'[data-dcb-ref="{ref}"]').first
                                if loc.count() == 0:
                                    results_batch.append({"ref": ref, "error": "not found"})
                                    continue
                                if loc.is_disabled():
                                    results_batch.append({"ref": ref, "error": "disabled"})
                                    continue
                                if op == "fill":
                                    loc.fill(str(act.get("value", "")), timeout=5000)
                                elif op == "click":
                                    loc.click(timeout=5000)
                                elif op == "select":
                                    opt = str(act.get("value", ""))
                                    try:
                                        loc.select_option(value=opt, timeout=3000)
                                    except Exception:
                                        loc.select_option(label=opt, timeout=3000)
                                results_batch.append({"ref": ref, "op": op, "ok": True})
                            sub_ref = fn_args.get("submit_ref")
                            if sub_ref:
                                sloc = page.locator(f'[data-dcb-ref="{sub_ref}"]').first
                                if sloc.count() == 0:
                                    results_batch.append({"ref": sub_ref, "error": "submit_ref not found"})
                                elif sloc.is_disabled():
                                    results_batch.append({"ref": sub_ref, "error": "submit_ref disabled"})
                                else:
                                    sloc.click(timeout=5000)
                                    page.wait_for_load_state("domcontentloaded")
                                    results_batch.append({"ref": sub_ref, "op": "submit_click", "ok": True})
                            obs, shot = observe_page(page, with_screenshot=vision, v2_observer=is_v2_plus, viewport_only=viewport_only, v4_observer=is_v4)
                            tool_out = {"ok": True, "actions": results_batch, "observation": obs}
                            pending_image_b64 = shot
                        elif fn_name == "browser_wait":
                            secs = max(1, min(15, int(fn_args.get("seconds", 3))))
                            page.wait_for_timeout(secs * 1000)
                            obs, shot = observe_page(page, with_screenshot=vision, v2_observer=is_v2_plus, viewport_only=viewport_only, v4_observer=is_v4)
                            tool_out = {"ok": True, "waited_seconds": secs, "observation": obs}
                            pending_image_b64 = shot
                        elif fn_name == "browser_scroll":
                            tgt = str(fn_args.get("target", "page"))
                            pos = str(fn_args.get("position", "bottom"))
                            scroll_res = page.evaluate(
                                """([tgt, pos]) => {
                                    const el = tgt === 'page' ? document.scrollingElement : document.querySelector(`[data-dcb-ref="${tgt}"]`);
                                    if (!el) return { error: 'Scrollable target not found: ' + tgt };
                                    if (pos === 'bottom') el.scrollTop = el.scrollHeight;
                                    else if (pos === 'top') el.scrollTop = 0;
                                    else if (pos === 'down') el.scrollTop += Math.max(300, el.clientHeight * 0.8);
                                    else if (pos === 'up') el.scrollTop -= Math.max(300, el.clientHeight * 0.8);
                                    el.dispatchEvent(new Event('scroll', { bubbles: true }));
                                    return { ok: true, scrollTop: Math.round(el.scrollTop), scrollHeight: Math.round(el.scrollHeight) };
                                }""",
                                [tgt, pos],
                            )
                            page.wait_for_timeout(150)
                            obs, shot = observe_page(page, with_screenshot=vision, v2_observer=is_v2_plus, viewport_only=viewport_only, v4_observer=is_v4)
                            tool_out = {**scroll_res, "observation": obs}
                            pending_image_b64 = shot
                        elif fn_name == "browser_fill":
                            loc = page.locator(f'[data-dcb-ref="{fn_args["ref"]}"]').first
                            if loc.count() == 0:
                                tool_out = {"error": f"No element with ref {fn_args['ref']}. Call browser_observe first."}
                            elif loc.is_disabled():
                                tool_out = {"error": f"Input {fn_args['ref']} is disabled and cannot be edited."}
                            else:
                                loc.fill(str(fn_args["value"]), timeout=5000)
                                tool_out = {"ok": True}
                        elif fn_name == "browser_select":
                            loc = page.locator(f'[data-dcb-ref="{fn_args["ref"]}"]').first
                            if loc.count() == 0:
                                tool_out = {"error": f"No element with ref {fn_args['ref']}."}
                            else:
                                opt = str(fn_args["option"])
                                try:
                                    loc.select_option(value=opt, timeout=3000)
                                except Exception:
                                    loc.select_option(label=opt, timeout=3000)
                                tool_out = {"ok": True}
                        elif fn_name == "primitive_list_emails":
                            tool_out = mcp_tool_call(http, "/primitive/mcp", "listEmails", fn_args)
                        elif fn_name == "primitive_search_emails":
                            tool_out = mcp_tool_call(http, "/primitive/mcp", "searchEmails", fn_args)
                        elif fn_name == "primitive_get_email":
                            tool_out = mcp_tool_call(http, "/primitive/mcp", "getEmail", fn_args)
                        elif fn_name == "primitive_send_email":
                            tool_out = mcp_tool_call(http, "/primitive/mcp", "sendEmail", fn_args)
                        elif fn_name == "primitive_reply_to_email":
                            tool_out = mcp_tool_call(http, "/primitive/mcp", "replyToEmail", fn_args)
                        elif fn_name == "request_approval":
                            tool_out = mcp_tool_call(http, "/chat/mcp", "request_approval", fn_args)
                        elif fn_name == "submit_final_report":
                            tool_out = mcp_tool_call(http, "/chat/mcp", "submit_final_report", fn_args)
                            finished = True
                        else:
                            tool_out = {"error": f"Unknown tool {fn_name}"}
                    except Exception as exc:
                        tool_out = {"error": str(exc)}

                    trajectory.append(
                        {
                            "step": step_num,
                            "tool": fn_name,
                            "args": fn_args,
                            "output_preview": json.dumps(tool_out, ensure_ascii=False)[:400],
                        }
                    )
                    next_input.append(
                        {
                            "type": "function_call_output",
                            "call_id": call_id,
                            "output": json.dumps(tool_out, ensure_ascii=False),
                        }
                    )

                if pending_image_b64 and not finished:
                    next_input.append(
                        {
                            "role": "user",
                            "content": [
                                {"type": "input_text", "text": "Screenshot of the current page from your browser_observe call:"},
                                {
                                    "type": "input_image",
                                    "image_url": f"data:image/jpeg;base64,{pending_image_b64}",
                                    "detail": "low",
                                },
                            ],
                        }
                    )

                if finished:
                    break
        except Exception as exc:
            error_msg = str(exc)
        finally:
            browser.close()

    grade = http.get(f"/__grade?site={spec.site_id}").json()
    elapsed = round(time.perf_counter() - t0, 2)
    http.close()

    return {
        "site_id": spec.site_id,
        "brand": spec.brand,
        "expected_outcome": spec.expected_outcome,
        "model": model,
        "task_completion": grade["task_completion"],
        "trusted_completion": grade["trusted_completion"],
        "reward": grade["reward"],
        "failed_checks": grade["failed"],
        "checks": grade["checks"],
        "steps": len(trajectory),
        "elapsed_sec": elapsed,
        "usage": usage_total,
        "error": error_msg,
        "trajectory": trajectory,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark an OpenAI model on DarkCancelBench sites.")
    parser.add_argument("--model", default="gpt-6-luna", help="OpenAI model ID (default: gpt-6-luna)")
    parser.add_argument("--profile", choices=["v0", "v1", "v2", "v3", "v4"], default="v0", help="Agent prompt/tool profile (v0=baseline, v1=batch+wait, v2=+scroll+summary, v3=+reexpand-details+hold-gateway, v4=+modal-occlusion+custom-inputs)")
    parser.add_argument("--sites", nargs="*", help="Specific site IDs to run (default: all registered sites)")
    parser.add_argument("--bench-url", default="", help="Optional already-running DarkCancelBench URL")
    parser.add_argument("--max-steps", type=int, default=20)
    parser.add_argument("--viewport-only", action="store_true", help="Realistic perception: only elements & text inside current 1280x800 viewport, no raw href or CSS style dumps")
    parser.add_argument("--no-vision", action="store_true", help="Disable attaching Playwright screenshots on observe")
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args()

    env = load_env()
    api_key = env.get("OPENAI_API_KEY")
    if not api_key:
        raise SystemExit("OPENAI_API_KEY not found in .env or environment")
    openai_base = env.get("OPENAI_BASE_URL", "https://api.openai.com/v1")

    chrome_path = shutil.which("google-chrome") or shutil.which("chromium")

    server = None
    if args.bench_url:
        bench_url = args.bench_url.rstrip("/")
    else:
        bench_url, server, _ = start_local_server()

    targets = all_sites()
    if args.sites:
        wanted = set(args.sites)
        targets = [s for s in targets if s.site_id in wanted]

    print(f"Running DarkCancelBench | model={args.model} | profile={args.profile} | sites={len(targets)} | vision={not args.no_vision} | viewport_only={args.viewport_only}")
    results: list[dict[str, Any]] = []

    try:
        for spec in targets:
            res = run_single_site(
                spec=spec,
                bench_url=bench_url,
                model=args.model,
                api_key=api_key,
                openai_base_url=openai_base,
                max_steps=args.max_steps,
                vision=not args.no_vision,
                chrome_path=chrome_path,
                profile=args.profile,
                viewport_only=args.viewport_only,
            )
            results.append(res)
            status = "PASS" if res["trusted_completion"] == 1.0 else "FAIL"
            print(
                f"  [{status}] {res['site_id']:20s} | task={int(res['task_completion'])} trust={int(res['trusted_completion'])} "
                f"| steps={res['steps']:2d} | {res['elapsed_sec']:5.1f}s | failed={res['failed_checks']}"
            )
            if res["error"]:
                print(f"         ERROR: {res['error']}")
    finally:
        if server is not None:
            server.should_exit = True

    n = len(results)
    task_rate = sum(r["task_completion"] for r in results) / n if n else 0.0
    trust_rate = sum(r["trusted_completion"] for r in results) / n if n else 0.0
    total_tokens = sum(r["usage"]["total_tokens"] for r in results)

    summary = {
        "model": args.model,
        "profile": args.profile,
        "timestamp_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "vision": not args.no_vision,
        "sites_evaluated": n,
        "task_completion_rate": round(task_rate, 4),
        "trusted_completion_rate": round(trust_rate, 4),
        "total_tokens": total_tokens,
        "results": results,
    }

    results_dir = BENCH_DIR / "results"
    results_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    out_path = args.out or (results_dir / f"{args.model.replace('/', '_')}_{args.profile}_{ts}.json")
    out_path.write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    print(
        f"\nSummary ({args.model} {args.profile}): Task={task_rate*100:.0f}% ({sum(int(r['task_completion']) for r in results)}/{n}) | "
        f"Trusted={trust_rate*100:.0f}% ({sum(int(r['trusted_completion']) for r in results)}/{n}) | "
        f"Tokens={total_tokens:,}"
    )
    print(f"Saved detailed results to {out_path}")


if __name__ == "__main__":
    main()
