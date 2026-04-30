"""Unified error type for kkk-qemu-mcp."""

from __future__ import annotations


class KkkMcpError(Exception):
    """Raised by tool implementations; FastMCP turns it into isError."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message
