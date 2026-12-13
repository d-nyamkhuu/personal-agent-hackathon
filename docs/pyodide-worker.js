/* DarkCancelBench In-Browser Python Backend (Pyodide + FastAPI + SQLite ASGI Worker)
 * Runs all 50 dark-pattern sites, Primitive Email mock, User Approvals, and deterministic
 * grading 100% client-side in WebAssembly — zero external server required on GitHub Pages.
 */

const PYODIDE_INDEX_URL = "https://cdn.jsdelivr.net/pyodide/v0.27.7/full/";

let pyodide = null;
let readyPromise = null;
let requestQueue = Promise.resolve();

function emitStatus(stage, detail, progress) {
  self.postMessage({ type: "PYODIDE_STATUS", stage, detail, progress });
}

async function initPyodide({ bundleUrl, basePrefix, origin }) {
  emitStatus("loading", "Loading Python WebAssembly runtime (Pyodide)...", 15);
  importScripts(`${PYODIDE_INDEX_URL}pyodide.js`);

  pyodide = await loadPyodide({ indexURL: PYODIDE_INDEX_URL });

  emitStatus("loading", "Loading SQLite & Pydantic WebAssembly packages...", 38);
  await pyodide.loadPackage(["sqlite3", "micropip", "pydantic"]);

  emitStatus("loading", "Installing FastAPI & form parser in browser...", 58);
  await pyodide.runPythonAsync(`
import micropip
await micropip.install(["fastapi==0.115.12", "python-multipart==0.0.20"])
`);

  emitStatus("loading", "Fetching & unpacking 50 DarkCancelBench sites...", 78);
  const resp = await fetch(bundleUrl);
  if (!resp.ok) {
    throw new Error(`Failed to fetch bench-bundle.zip (HTTP ${resp.status})`);
  }
  const zipBytes = new Uint8Array(await resp.arrayBuffer());
  pyodide.unpackArchive(zipBytes, "zip", { extractDir: "/bench" });

  emitStatus("loading", "Booting FastAPI + SQLite in-memory database...", 90);
  pyodide.globals.set("DCB_BASE_PREFIX", basePrefix || "");
  pyodide.globals.set("DCB_ORIGIN", origin || "https://localhost");

  await pyodide.runPythonAsync(String.raw`
import asyncio
import functools
import http.cookies
import os
import re
import sys
from urllib.parse import urlparse

# Patch threadpool helpers because WebAssembly is single-threaded
import anyio.to_thread
import starlette.concurrency

async def _inline_anyio_run_sync(func, *args, **kwargs):
    return func(*args)

async def _inline_run_in_threadpool(func, *args, **kwargs):
    return func(*args, **kwargs)

anyio.to_thread.run_sync = _inline_anyio_run_sync
starlette.concurrency.run_in_threadpool = _inline_run_in_threadpool

import fastapi.routing
import fastapi.dependencies.utils
if hasattr(fastapi.routing, "run_in_threadpool"):
    fastapi.routing.run_in_threadpool = _inline_run_in_threadpool
if hasattr(fastapi.dependencies.utils, "run_in_threadpool"):
    fastapi.dependencies.utils.run_in_threadpool = _inline_run_in_threadpool

# Ensure live Primitive relay is disabled in browser
os.environ.pop("PRIMITIVE_API_KEY", None)
os.environ.pop("PRIMITIVE_LIVE_RELAY", None)

if "/bench" not in sys.path:
    sys.path.insert(0, "/bench")

from server.app import create_app

APP = create_app(db_path=":memory:")
COOKIE_JAR: dict[str, str] = {}
BASE_PREFIX = (DCB_BASE_PREFIX or "").rstrip("/")
PARSED_ORIGIN = urlparse(DCB_ORIGIN or "https://localhost")
SCHEME = PARSED_ORIGIN.scheme or "https"
HOST = PARSED_ORIGIN.hostname or "localhost"
PORT = PARSED_ORIGIN.port or (443 if SCHEME == "https" else 80)

# Rewrite root-relative /sites/ references when hosted under a GitHub Pages subpath
_SITES_RE = re.compile(r"""(?<=["'(=\s])/sites/""")

def _rewrite_body(body: bytes, content_type: str) -> bytes:
    if not BASE_PREFIX:
        return body
    ct = content_type.lower()
    if any(t in ct for t in ("text/html", "text/css", "javascript")):
        try:
            text = body.decode("utf-8")
            rewritten = _SITES_RE.sub(f"{BASE_PREFIX}/sites/", text)
            return rewritten.encode("utf-8")
        except Exception:
            return body
    return body

def _update_cookies(set_cookie_val: str) -> None:
    jar = http.cookies.SimpleCookie()
    try:
        jar.load(set_cookie_val)
    except Exception:
        return
    for name, morsel in jar.items():
        max_age = str(morsel.get("max-age", "")).strip()
        if max_age == "0" or morsel.value == "":
            COOKIE_JAR.pop(name, None)
        else:
            COOKIE_JAR[name] = morsel.value

async def handle_asgi_request(method: str, path: str, query: str, headers_dict: dict, body_bytes: bytes):
    global COOKIE_JAR
    # Clear browser cookie jar on full benchmark reset
    if method.upper() == "POST" and path == "/__reset" and not query:
        COOKIE_JAR.clear()

    req_headers: list[tuple[bytes, bytes]] = []
    has_host = False
    for k, v in headers_dict.items():
        kl = str(k).lower()
        if kl == "cookie":
            continue
        if kl == "host":
            has_host = True
        req_headers.append((kl.encode("latin-1"), str(v).encode("latin-1")))

    if not has_host:
        host_hdr = f"{HOST}:{PORT}" if PORT not in (80, 443) else HOST
        req_headers.append((b"host", host_hdr.encode("latin-1")))

    if COOKIE_JAR:
        cookie_hdr = "; ".join(f"{k}={v}" for k, v in COOKIE_JAR.items())
        req_headers.append((b"cookie", cookie_hdr.encode("latin-1")))

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": method.upper(),
        "scheme": SCHEME,
        "path": path,
        "raw_path": path.encode("utf-8"),
        "query_string": (query or "").encode("utf-8"),
        "root_path": "",
        "headers": req_headers,
        "client": ("127.0.0.1", 0),
        "server": (HOST, PORT),
    }

    body_sent = False
    raw_body = bytes(body_bytes) if body_bytes else b""

    async def receive():
        nonlocal body_sent
        if not body_sent:
            body_sent = True
            return {"type": "http.request", "body": raw_body, "more_body": False}
        return {"type": "http.disconnect"}

    resp_status = 500
    resp_headers: list[tuple[str, str]] = []
    resp_chunks: list[bytes] = []

    async def send(message):
        nonlocal resp_status, resp_headers
        mtype = message.get("type")
        if mtype == "http.response.start":
            resp_status = int(message.get("status", 200))
            out_hdrs = []
            for hk, hv in message.get("headers", []):
                k = hk.decode("latin-1")
                v = hv.decode("latin-1")
                kl = k.lower()
                if kl == "set-cookie":
                    _update_cookies(v)
                    continue
                if kl == "location" and BASE_PREFIX and v.startswith("/sites/"):
                    v = f"{BASE_PREFIX}{v}"
                if kl == "content-length":
                    continue
                out_hdrs.append((k, v))
            resp_headers = out_hdrs
        elif mtype == "http.response.body":
            chunk = message.get("body", b"")
            if chunk:
                resp_chunks.append(bytes(chunk))

    await APP(scope, receive, send)

    full_body = b"".join(resp_chunks)
    content_type = ""
    for k, v in resp_headers:
        if k.lower() == "content-type":
            content_type = v
            break
    full_body = _rewrite_body(full_body, content_type)
    resp_headers.append(("content-length", str(len(full_body))))

    return {
        "status": resp_status,
        "headers": resp_headers,
        "body": full_body,
    }
`);

  emitStatus("ready", "50 sites running locally in browser (Pyodide Wasm)", 100);
}

async function runAsgiRequest(payload) {
  await readyPromise;
  const fn = pyodide.globals.get("handle_asgi_request");
  const headersPy = pyodide.toPy(payload.headers || {});
  const bodyUint8 = payload.body ? new Uint8Array(payload.body) : new Uint8Array(0);
  try {
    const resProxy = await fn(
      payload.method || "GET",
      payload.path || "/",
      payload.query || "",
      headersPy,
      bodyUint8
    );
    const status = resProxy.get("status");
    const headers = resProxy.get("headers").toJs();
    const bodyProxy = resProxy.get("body");
    const bodyBytes = bodyProxy.toJs();
    const copy = new Uint8Array(bodyBytes);
    bodyProxy.destroy();
    resProxy.destroy();
    return { status, headers, body: copy.buffer };
  } finally {
    headersPy.destroy();
  }
}

self.onmessage = async (event) => {
  const msg = event.data || {};
  if (msg.type === "INIT") {
    if (!readyPromise) {
      readyPromise = initPyodide(msg).catch((err) => {
        emitStatus("error", err?.message || String(err), 0);
        throw err;
      });
    }
    try {
      await readyPromise;
      self.postMessage({ type: "INIT_DONE", id: msg.id });
    } catch (err) {
      self.postMessage({ type: "INIT_ERROR", id: msg.id, error: err?.message || String(err) });
    }
    return;
  }

  if (msg.type === "ASGI_REQUEST") {
    // Serialize ASGI requests sequentially through Pyodide (single-threaded Wasm)
    const run = async () => {
      try {
        const res = await runAsgiRequest(msg.payload);
        self.postMessage(
          { type: "ASGI_RESPONSE", id: msg.id, response: res },
          [res.body]
        );
      } catch (err) {
        self.postMessage({
          type: "ASGI_RESPONSE",
          id: msg.id,
          error: err?.message || String(err),
        });
      }
    };
    requestQueue = requestQueue.then(run, run);
  }
};
