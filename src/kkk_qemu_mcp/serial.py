"""Read the QEMU serial log file incrementally.

QEMU is started with `-serial file:<workdir>/serial.log`, so all guest UART
output lands in a regular file. The MCP tool returns bytes plus the next
offset; the agent calls back with that offset to stream forward.
"""

from __future__ import annotations

from pathlib import Path

from .errors import KkkMcpError


class SerialReader:
    def __init__(self, path: Path) -> None:
        self.path = path

    def read(self, offset: int = 0, max_bytes: int = 8192) -> dict:
        if not self.path.exists():
            return {"data": b"", "next_offset": offset, "eof": True, "size": 0}
        if offset < 0:
            raise KkkMcpError("bad_offset", f"offset must be >=0, got {offset}")
        if max_bytes <= 0 or max_bytes > 1_048_576:
            raise KkkMcpError(
                "bad_max_bytes", f"max_bytes must be 1..1048576, got {max_bytes}"
            )
        try:
            with open(self.path, "rb") as f:
                f.seek(offset)
                data = f.read(max_bytes)
        except OSError as e:
            raise KkkMcpError("serial_read_failed", str(e)) from e
        size = self.path.stat().st_size
        return {
            "data": data,
            "next_offset": offset + len(data),
            "eof": (offset + len(data)) >= size,
            "size": size,
        }

    def clear(self) -> dict:
        try:
            self.path.write_bytes(b"")
        except OSError as e:
            raise KkkMcpError("serial_clear_failed", str(e)) from e
        return {"ok": True}
