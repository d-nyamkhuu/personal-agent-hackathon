"""The seam between CancelGuard and the model runtime that drives its tools.

An `AgentRuntime` runs one conversational turn at a time. All of CancelGuard's tools (browser,
email, approvals, report) reach it as one MCP server at `mcp_url`, and every safety check runs
inside that server, so a runtime only has to call tools and return text.

A runtime MUST also keep its model away from anything outside those tools: no shell or file
access, no network, and no API keys in the model process's environment. `CodexRuntime` does this
with a read-only sandbox, disabled built-in tools, and a scrubbed env; a new runtime (Claude Agent
SDK, for example) must do the equivalent.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class RuntimeResult:
    thread_id: str
    final_response: str
    usage: dict[str, int] = field(default_factory=dict)


class AgentRuntime(Protocol):
    def start(self, *, mcp_url: str, workdir: Path) -> None:
        """Connect to CancelGuard's MCP tools server; called once before the first turn."""
        ...

    def run_turn(self, *, thread_id: str, instructions: str, text: str) -> RuntimeResult:
        """Resume `thread_id` (or start a new thread with `instructions` if it is empty or gone) and run `text`."""
        ...

    def close(self) -> None: ...
