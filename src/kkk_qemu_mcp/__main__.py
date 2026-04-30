"""CLI entry point: stdio (default, for Claude Code) or sse (for remote/debug)."""

from __future__ import annotations

import argparse
import sys


def main() -> None:
    ap = argparse.ArgumentParser(
        prog="kkk-qemu-mcp",
        description="MCP server driving QEMU + GDB for RISC-V OS development.",
    )
    ap.add_argument(
        "--transport",
        choices=["stdio", "sse"],
        default="stdio",
        help="MCP transport. stdio is the default for Claude Code.",
    )
    ap.add_argument("--host", default="127.0.0.1", help="(sse only) bind host")
    ap.add_argument("--port", type=int, default=8765, help="(sse only) bind port")
    args = ap.parse_args()

    from .server import mcp

    if args.transport == "sse":
        # Configure host/port via settings, since older FastMCP run() may not
        # accept them as kwargs.
        try:
            mcp.settings.host = args.host
            mcp.settings.port = args.port
        except AttributeError:
            pass
        try:
            mcp.run(transport="sse", host=args.host, port=args.port)
        except TypeError:
            mcp.run(transport="sse")
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    sys.exit(main())
