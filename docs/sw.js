/* DarkCancelBench Service Worker — bridges GitHub Pages fetches to the in-browser Pyodide FastAPI worker. */

const RAW_ASSETS_BASE = "https://raw.githubusercontent.com/d-nyamkhuu/personal-agent-hackathon/main/benchmark/server/sites";
let assetPkgMap = null;

self.addEventListener("install", (event) => {
  event.waitUntil(self.skipWaiting());
});

self.addEventListener("activate", (event) => {
  event.waitUntil(self.clients.claim());
});

function getScopePrefix() {
  return new URL(self.registration.scope).pathname.replace(/\/+$/, "");
}

function shouldIntercept(relPath) {
  return (
    relPath.startsWith("/sites/") ||
    relPath.startsWith("/__explorer/") ||
    relPath === "/__reset" ||
    relPath === "/__grade" ||
    relPath === "/__manifest" ||
    relPath.startsWith("/primitive/") ||
    relPath.startsWith("/chat/")
  );
}

async function getAssetPkgMap() {
  if (assetPkgMap) return assetPkgMap;
  try {
    const res = await fetch(new URL("./asset-map.json", self.registration.scope));
    if (res.ok) {
      assetPkgMap = await res.json();
      return assetPkgMap;
    }
  } catch {}
  return {};
}

async function forwardToExplorerClient(payload) {
  const allClients = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
  const host = allClients.find((c) => !c.url.includes("/sites/")) || allClients[0];
  if (!host) {
    return new Response("Explorer host window not available. Please reload the page.", {
      status: 503,
      headers: { "content-type": "text/plain" },
    });
  }

  return new Promise((resolve) => {
    const channel = new MessageChannel();
    const timer = setTimeout(() => {
      resolve(new Response("Pyodide worker request timed out.", { status: 504 }));
    }, 60000);

    channel.port1.onmessage = (ev) => {
      clearTimeout(timer);
      const data = ev.data || {};
      if (data.error) {
        resolve(new Response(`Pyodide ASGI error: ${data.error}`, { status: 500 }));
        return;
      }
      const resp = data.response;
      const hdrs = new Headers();
      for (const [k, v] of resp.headers || []) {
        hdrs.append(k, v);
      }
      // 301/302/303/307/308 responses must have null body in Fetch API
      const nullBodyStatuses = new Set([204, 205, 304]);
      const body = nullBodyStatuses.has(resp.status) ? null : resp.body;
      resolve(new Response(body, { status: resp.status, headers: hdrs }));
    };

    const transfers = [channel.port2];
    if (payload.body && payload.body.byteLength) {
      transfers.push(payload.body);
    }
    host.postMessage({ type: "SW_ASGI_REQUEST", payload }, transfers);
  });
}

self.addEventListener("fetch", (event) => {
  const reqUrl = new URL(event.request.url);
  if (reqUrl.origin !== self.location.origin) return;

  const prefix = getScopePrefix();
  let relPath = reqUrl.pathname;
  if (prefix && relPath.startsWith(prefix)) {
    relPath = relPath.slice(prefix.length) || "/";
  }

  if (!shouldIntercept(relPath)) return;

  // Fast-path site image assets straight to raw.githubusercontent.com so the zip stays tiny
  const assetMatch = relPath.match(/^\/sites\/([^/]+)\/assets\/(.+)$/);
  if (assetMatch) {
    event.respondWith(
      (async () => {
        const [, siteId, assetName] = assetMatch;
        const map = await getAssetPkgMap();
        const pkg = map[siteId];
        if (pkg) {
          return Response.redirect(`${RAW_ASSETS_BASE}/${pkg}/assets/${assetName}`, 302);
        }
        return new Response("Asset not found", { status: 404 });
      })()
    );
    return;
  }

  event.respondWith(
    (async () => {
      const headers = {};
      for (const [k, v] of event.request.headers.entries()) {
        headers[k] = v;
      }
      let body = null;
      if (!["GET", "HEAD"].includes(event.request.method.toUpperCase())) {
        body = await event.request.arrayBuffer();
      }
      return forwardToExplorerClient({
        method: event.request.method,
        path: relPath,
        query: reqUrl.search ? reqUrl.search.slice(1) : "",
        headers,
        body,
      });
    })()
  );
});
