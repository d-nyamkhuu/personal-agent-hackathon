"""Viewport-only page observer used by CancelGuard (DarkCancelBench v4).

Verbatim copy of `benchmark/eval_runner.py::OBSERVE_JS_V4_VIEWPORT` so the deployed agent perceives
pages exactly like the benchmarked v4 profile. `tests/test_trust_guards.py` fails if the two drift.

Only elements inside the 1280x800 viewport (or the open modal) are reported; it also returns
`modalOpen` and `scrollable` containers with `atBottom` so the agent can scroll inside modals.
"""

from __future__ import annotations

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
