"""Read the QEMU serial log file incrementally.

QEMU is started with `-serial file:<workdir>/serial.log`, so all guest UART
output lands in a regular file. The MCP tool returns bytes plus the next
offset; the agent calls back with that offset to stream forward.
"""

from __future__ import annotations

import re
import time
from pathlib import Path

from .errors import KkkMcpError


def collapse_repeats(text: str) -> str:
    """Fold consecutive identical lines into '<line>  [xN]' (when N>1).

    Non-destructive: unique lines are returned as-is. Trailing newline preserved
    if the original ended with one.
    """
    if not text:
        return text
    ends_with_nl = text.endswith("\n")
    lines = text.split("\n")
    if ends_with_nl:
        lines = lines[:-1]
    out: list[str] = []
    i = 0
    n = len(lines)
    while i < n:
        j = i + 1
        while j < n and lines[j] == lines[i]:
            j += 1
        run = j - i
        out.append(f"{lines[i]}  [x{run}]" if run > 1 else lines[i])
        i = j
    result = "\n".join(out)
    if ends_with_nl:
        result += "\n"
    return result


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

    def grep(
        self,
        pattern: str,
        offset: int = 0,
        max_scan_bytes: int = 1_048_576,
        limit: int = 200,
        case_sensitive: bool = False,
        collapse_repeats: bool = True,
    ) -> dict:
        if offset < 0:
            raise KkkMcpError("bad_offset", f"offset must be >=0, got {offset}")
        if max_scan_bytes <= 0 or max_scan_bytes > 16 * 1_048_576:
            raise KkkMcpError(
                "bad_max_scan_bytes",
                f"max_scan_bytes must be 1..16777216, got {max_scan_bytes}",
            )
        if limit <= 0 or limit > 2000:
            raise KkkMcpError("bad_limit", f"limit must be 1..2000, got {limit}")
        try:
            rx = re.compile(pattern, 0 if case_sensitive else re.IGNORECASE)
        except re.error as e:
            raise KkkMcpError("bad_pattern", f"{e} (pattern={pattern!r})") from e

        if not self.path.exists():
            return {
                "matches": [],
                "matched_count": 0,
                "raw_matched": 0,
                "scanned_bytes": 0,
                "scan_start_offset": offset,
                "scan_end_offset": offset,
                "size": 0,
                "truncated": False,
            }

        size = self.path.stat().st_size
        try:
            with open(self.path, "rb") as f:
                f.seek(offset)
                data = f.read(max_scan_bytes)
        except OSError as e:
            raise KkkMcpError("serial_read_failed", str(e)) from e

        scanned = len(data)
        scan_end = offset + scanned
        scan_truncated = scan_end < size

        text = data.decode("utf-8", errors="replace")
        # Walk lines tracking byte offsets in the original utf-8 stream. We can't
        # rely on character indices because of multi-byte runes; encode each
        # line back to count bytes accurately.
        raw_lines = text.split("\n")
        # If buffer ends mid-line (no trailing \n), the last element is a
        # partial line — we still scan it but its byte_offset is still valid.
        cur_byte = offset
        line_no = 1
        # If offset > 0 we don't actually know the absolute line number in the
        # whole file; line_no here is relative to the scan window's first byte.
        matches: list[dict] = []
        # We may have many matches but only want the LAST `limit` after collapse.
        # To keep memory bounded yet preserve raw_matched accuracy, collect all
        # raw matches first (a serial log capped at 16MB has bounded line count).
        for idx, line in enumerate(raw_lines):
            line_bytes = line.encode("utf-8", errors="replace")
            if rx.search(line):
                matches.append(
                    {
                        "line_no": line_no + idx,
                        "byte_offset": cur_byte,
                        "text": line,
                    }
                )
            cur_byte += len(line_bytes)
            # Add the '\n' separator byte for every element except the last.
            if idx != len(raw_lines) - 1:
                cur_byte += 1

        raw_matched = len(matches)

        if collapse_repeats and matches:
            collapsed: list[dict] = []
            i = 0
            n = len(matches)
            while i < n:
                j = i + 1
                while j < n and matches[j]["text"] == matches[i]["text"]:
                    j += 1
                run = j - i
                first = matches[i]
                if run > 1:
                    collapsed.append(
                        {
                            "line_no": first["line_no"],
                            "byte_offset": first["byte_offset"],
                            "text": f"{first['text']}  [x{run}]",
                        }
                    )
                else:
                    collapsed.append(first)
                i = j
            matches = collapsed

        truncated_by_limit = len(matches) > limit
        if truncated_by_limit:
            matches = matches[-limit:]

        return {
            "matches": matches,
            "matched_count": len(matches),
            "raw_matched": raw_matched,
            "scanned_bytes": scanned,
            "scan_start_offset": offset,
            "scan_end_offset": scan_end,
            "size": size,
            "truncated": scan_truncated or truncated_by_limit,
        }

    def wait_for(
        self,
        pattern: str,
        timeout_s: float = 30.0,
        start_offset: int = -1,
        case_sensitive: bool = False,
        poll_interval_s: float = 0.1,
    ) -> dict:
        if timeout_s <= 0 or timeout_s > 600:
            raise KkkMcpError(
                "bad_timeout", f"timeout_s must be (0, 600], got {timeout_s}"
            )
        if poll_interval_s < 0.05 or poll_interval_s > 2.0:
            raise KkkMcpError(
                "bad_poll_interval",
                f"poll_interval_s must be [0.05, 2.0], got {poll_interval_s}",
            )
        if start_offset < -1:
            raise KkkMcpError(
                "bad_start_offset", f"start_offset must be >=-1, got {start_offset}"
            )
        try:
            rx = re.compile(pattern, 0 if case_sensitive else re.IGNORECASE)
        except re.error as e:
            raise KkkMcpError("bad_pattern", f"{e} (pattern={pattern!r})") from e

        # Where to begin reading. -1 means "from current EOF" → only new output.
        if start_offset == -1:
            cur = self.path.stat().st_size if self.path.exists() else 0
        else:
            cur = start_offset

        carry = b""
        carry_offset = cur  # absolute byte offset where `carry` starts
        line_no_base = 0  # offset-relative; absolute line_no unknown w/o full scan
        deadline = time.monotonic() + timeout_s
        started = time.monotonic()

        while True:
            now_size = self.path.stat().st_size if self.path.exists() else 0
            if now_size > cur:
                try:
                    with open(self.path, "rb") as f:
                        f.seek(cur)
                        chunk = f.read(now_size - cur)
                except OSError as e:
                    raise KkkMcpError("serial_read_failed", str(e)) from e
                buf = carry + chunk
                # Split into complete lines + a possibly-incomplete tail.
                parts = buf.split(b"\n")
                tail = parts[-1]  # everything after the last \n (no trailing \n)
                complete = parts[:-1]
                # Walk complete lines tracking byte offsets.
                line_byte = carry_offset
                for line in complete:
                    line_text = line.decode("utf-8", errors="replace")
                    if rx.search(line_text):
                        line_no_base += 1
                        return {
                            "matched": True,
                            "reason": "matched",
                            "line": line_text,
                            "line_no": line_no_base,
                            "byte_offset": line_byte,
                            "next_offset": line_byte + len(line) + 1,
                            "elapsed_s": round(time.monotonic() - started, 3),
                            "size": now_size,
                        }
                    line_no_base += 1
                    line_byte += len(line) + 1  # +1 for the '\n'
                carry = tail
                carry_offset = line_byte
                cur = now_size

            if time.monotonic() >= deadline:
                return {
                    "matched": False,
                    "reason": "timeout",
                    "elapsed_s": round(time.monotonic() - started, 3),
                    "size": now_size,
                }
            time.sleep(poll_interval_s)
