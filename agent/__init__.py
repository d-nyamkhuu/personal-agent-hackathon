"""CancelGuard — Minimalist personal subscription-cancellation agent.

Stack:
  - Codex SDK (`openai-codex`) as the default `AgentRuntime` (persistent multi-turn threads)
  - Photon 2.0 for iMessage chat & live YES/NO fee approvals
  - SmolVM for isolated cloud sandbox deployment
  - Notte + Notte Vault for cloud Chromium & zero-secret credential injection
  - Primitive for live email OTP & support-thread verification
  - TraceRoot for unified session tracing & post-run self-learning
"""

from __future__ import annotations

from .core import Agent, TurnReply
from .config import AgentConfig, load_config
from .chat import ChatBridge
from .photon import (
    extract_allowed_message,
    get_line_type,
    handles_match,
    load_cursor,
    run_photon_server,
    save_cursor,
)

__all__ = [
    "AgentConfig",
    "Agent",
    "ChatBridge",
    "TurnReply",
    "extract_allowed_message",
    "get_line_type",
    "handles_match",
    "load_config",
    "load_cursor",
    "run_photon_server",
    "save_cursor",
]
