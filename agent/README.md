# CancelGuard Personal Agent

The subscription-cancellation agent. It is built on the **OpenAI Codex Python SDK** (`openai-codex`) and uses each of the hackathon's services:

1. **Codex SDK** (`agent/codex_runtime.py`) — The default `AgentRuntime`: one persistent `Codex` app-server client with per-conversation threads (`thread_start` / `thread_resume`), given the site catalog + dark-pattern playbook in `developer_instructions`. Every message goes straight to Codex.
2. **Photon 2.0** (`agent/photon.py`, `agent/chat.py`) — iMessage WebSocket transport (other Photon platforms opt-in via `PHOTON_ALLOWED_PLATFORMS`); `ChatBridge` runs the live YES/NO fee-approval gate.
3. **SmolVM Cloud** (`agent/Smolfile`, [deploy commands](../RUNNING.md#4-deploy-to-smolvm)) — Isolated cloud microVM running the entire agent (`python:3.12-slim` pre-baked with `openai-codex`).
4. **Notte + Notte Vault** (`agent/browser.py`) — Lazy-opened cloud Chromium browser with v3 dark-pattern tools and zero-secret credential injection (`{{VAULT_USERNAME}}` / `{{VAULT_PASSWORD}}`).
5. **Primitive Email** (`agent/primitive_client.py`) — Live email OTP & support-thread verification (`api.primitive.dev/v1`).
6. **TraceRoot** (`agent/tracing_traceroot.py` behind `agent/tracing.py`, `agent/learn.py`) — Unified session-grouped spans and post-run trace self-learning.

## Architecture

```text
agent/
├── core.py               # Agent: per-space threads, links, run records, learning; runtime-agnostic
├── runtime.py            # AgentRuntime interface (what a model runtime must provide and must lock down)
├── codex_runtime.py      # CodexRuntime: openai-codex app-server, read-only sandbox, scrubbed env
├── tools.py              # Streamable HTTP MCP server (browser, Primitive, approvals, links) + action gate
├── chat.py               # ChatBridge: channel-neutral YES/NO approvals, logins, turns
├── photon.py             # Photon 2.0 transport: iMessage in (WebSocket), replies out (REST)
├── browser.py            # BrowserSession tools over a BrowserProvider (Notte cloud or local Chromium)
├── primitive_client.py   # Live Primitive Cloud email REST/MCP client + OTP extraction
├── tracing.py            # Provider-neutral tracing facade + secret redaction
├── tracing_traceroot.py  # TraceRoot backend for tracing.py
├── learn.py              # Post-run lesson distiller (pluggable model call)
├── trust.py              # Hard fee limits, page fee verification, and atomic state store
├── catalog.py            # Site list loader (for instructions & vault lookup)
├── playbook.py           # Standing rules + dark-pattern playbook
├── config.py             # Secret-safe .env / .env.local loader
├── bench.py              # Benchmark trial runners (personal-agent-bench, DarkCancelBench)
└── cli.py                # CLI: serve, chat, doctor, bench-run
```

## Swapping an integration

Each integration sits behind one small interface; add a module, then select it where noted.

| To swap | Implement | Select it in |
| --- | --- | --- |
| Model runtime (Codex → Claude Agent SDK, ...) | `AgentRuntime` in `runtime.py`: `start(mcp_url, workdir)`, `run_turn(thread_id, instructions, text)`, `close()`. Point it at the one MCP server; give the model no shell, files, network or API keys. | `Agent(config, runtime=...)` |
| Chat channel (iMessage → WhatsApp, ...) | A transport that calls `ChatBridge.handle_message(..., send_reply=...)` for each inbound text, like `photon.run_photon_server`. Add the platform's display name to `playbook.CHANNEL_DISPLAY_NAMES`. | `cli.py` (`serve`) |
| Cloud browser (Notte → another CDP provider) | `BrowserProvider` in `browser.py`: `launch(playwright, vault_id) -> (browser, context, page, info)`, `stop(info)`. | `BrowserSession._providers` |
| Tracing (TraceRoot → another tracer) | `TracingBackend` in `tracing.py` (see `tracing_traceroot.py`). | `tracing._load_backend`, `TRACING_PROVIDER` |
| Lesson-learning model | `learn.Complete`: `(instructions, prompt) -> text`. | `Agent(config, complete=...)` |

Still coupled (each a small follow-up):
- `BrowserSession` takes `NotteConfig` and a Notte client, because Notte Vault (optional credential storage) lives there; providers receive a `vault_id`.
- `config.py` reads TraceRoot's `.traceroot/config.json`, and `LLMConfig` has `codex_*` fields.
- `cli.py serve` starts the Photon transport directly.
- Tool outputs and saved state use `notte_url` keys, and `chat.turn` spans are tagged `codex-sdk`.

## Quick Start

```bash
uv run python -m agent doctor   # what is configured
uv run python -m agent chat     # chat in the terminal (same agent as iMessage)
uv run python -m agent serve    # live iMessage agent
```

To deploy to SmolVM, follow [RUNNING.md](../RUNNING.md#4-deploy-to-smolvm): build the image once, then deploy, copy the code in, and start `serve`.
