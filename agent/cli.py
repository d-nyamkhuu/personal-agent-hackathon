"""Minimal CLI entrypoint for CancelGuard (`python -m agent`)."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import uuid
from dataclasses import replace
from pathlib import Path

import openai_codex

from .config import AgentConfig, load_config
from .chat import ChatBridge
from .photon import run_photon_server
from .primitive_client import PrimitiveEmailClient
from .tracing import flush_tracing, init_tracing


def _cmd_doctor(config: AgentConfig) -> int:
    prim_status = "not_configured"
    prim_email = config.primitive.email_address or None
    if config.primitive.is_configured:
        prim_status = f"configured ({'mcp' if config.primitive.mcp_url else 'rest'})"
        try:
            with PrimitiveEmailClient(config.primitive, timeout=5.0) as client:
                st = client.get_inbox_status()
                if not prim_email:
                    prim_email = client.resolve_sender_address() or None
                if st.get("ready") or st.get("receiving_ready"):
                    prim_status = f"live ({client.transport}, receiving_ready=true)"
        except Exception as exc:
            prim_status = f"unreachable ({type(exc).__name__})"

    report = {
        "codex_sdk": {
            "ready": config.llm.is_configured,
            "package": "openai-codex",
            "version": getattr(openai_codex, "__version__", "installed"),
            "model": config.llm.codex_model or "(codex default)",
        },
        "photon": {
            "ready": config.photon.is_configured,
            "project_id": config.photon.project_id or None,
            "platforms": list(config.photon.allowed_platforms),
            "sender_filter": (
                "allowlist"
                if config.photon.allowed_senders
                else ("open (PHOTON_ALLOW_ANY_SENDER=1)" if config.photon.allow_any_sender else "closed: no allowlist, all senders rejected")
            ),
        },
        "smolvm": {"in_smolvm": config.in_smolvm},
        "notte": {
            "ready": config.notte.is_configured,
            "backend": config.browser.backend,
            "api_url": config.notte.api_url,
        },
        "primitive": {
            "ready": config.primitive.is_configured,
            "status": prim_status,
            "email_address": prim_email,
        },
        "tracing": {
            "provider": config.tracing.provider,
            "ready": config.tracing.is_configured,
            "host_url": config.tracing.host_url,
            "project_id": config.tracing.project_id or None,
        },
    }
    print(json.dumps(report, indent=2))
    return 0


async def _cmd_chat(config: AgentConfig) -> int:
    bridge = ChatBridge(config)
    loop = asyncio.get_running_loop()

    async def send_reply(text: str, _: str) -> None:
        print(f"\n[CancelGuard]\n{text}\n")

    print("CancelGuard interactive Codex chat (type 'quit' to exit):")
    try:
        while True:
            try:
                line = await loop.run_in_executor(None, lambda: input("you> "))
            except (EOFError, KeyboardInterrupt):
                break
            cleaned = line.strip()
            if not cleaned:
                continue
            if cleaned.lower() in ("quit", "exit", "/quit"):
                break
            await bridge.handle_message(
                space_id="local_cli",
                user_id="cli-owner",
                platform="cli",
                text=cleaned,
                message_id=f"cli_{uuid.uuid4().hex[:8]}",
                send_reply=send_reply,
            )
    finally:
        for task in list(bridge.active_tasks.values()):
            task.cancel()
        bridge.agent.close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m agent", description="CancelGuard Personal Agent")
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable debug logging")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("doctor", help="Check readiness of Codex SDK, Photon, Notte, Primitive, and TraceRoot")

    for name, help_text in (
        ("serve", "Run the live Photon 2.0 WebSocket daemon backed by the Codex SDK"),
        ("chat", "Run an interactive local terminal chat backed by the Codex SDK"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--browser-backend", choices=("auto", "notte", "local"))
        p.add_argument("--codex-model", help="Override Codex model")
        p.add_argument("--bench-url", help="Override DarkCancelBench base URL")
        p.add_argument("--no-vision", action="store_true")

    p = sub.add_parser("bench-run", help="Run one personal-agent-bench trial (used by the Harbor adapter)")
    p.add_argument("--instruction-file", required=True, type=Path)
    p.add_argument("--workspace", default=Path("/workspace"), type=Path)
    p.add_argument("--out", default=Path("/logs/agent/cancelguard.json"), type=Path)
    p.add_argument("--suite", choices=("pab", "darkcancel"), default="pab", help="Which bench the task comes from")
    p.add_argument("--chat-url", default="", help="DarkCancelBench user-chat MCP URL (suite darkcancel)")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    if args.command == "bench-run":
        from .bench import run_bench_trial, run_darkcancel_trial

        text = args.instruction_file.read_text(encoding="utf-8")
        if args.suite == "darkcancel":
            if not args.chat_url:
                parser.error("--suite darkcancel needs --chat-url")
            res = run_darkcancel_trial(instruction=text, workspace=args.workspace, chat_url=args.chat_url, out_path=args.out)
        else:
            res = run_bench_trial(instruction=text, workspace=args.workspace, out_path=args.out)
        print(json.dumps({k: res.get(k) for k in ("reply", "steps", "elapsed_sec", "approvals", "reports_sent", "guardrail_blocks", "error")}, indent=2, default=str))
        return 1 if res.get("error") else 0

    cfg = load_config()
    if getattr(args, "browser_backend", None):
        cfg = replace(cfg, browser=replace(cfg.browser, backend=args.browser_backend))
    if getattr(args, "codex_model", None):
        cfg = replace(cfg, llm=replace(cfg.llm, codex_model=args.codex_model))
    if getattr(args, "no_vision", False):
        cfg = replace(cfg, llm=replace(cfg.llm, vision=False))
    if getattr(args, "bench_url", None):
        cfg = replace(cfg, bench_url=args.bench_url.rstrip("/"))

    if args.command == "doctor":
        return _cmd_doctor(cfg)

    init_tracing(cfg.tracing)
    try:
        if args.command == "serve":
            asyncio.run(run_photon_server(cfg))
            return 0
        if args.command == "chat":
            return asyncio.run(_cmd_chat(cfg))
    finally:
        flush_tracing()

    return 1


if __name__ == "__main__":
    sys.exit(main())
