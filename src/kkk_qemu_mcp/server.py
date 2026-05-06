"""MCP server: registers all tools on a FastMCP instance.

Tools delegate to the singleton Session under a per-call lock so concurrent
agent calls cannot corrupt the GDB state machine.
"""

from __future__ import annotations

from typing import Any

from mcp.server.fastmcp import FastMCP

from .errors import KkkMcpError
from .qemu import LaunchConfig
from .serial import collapse_repeats as _collapse_repeats
from .session import get_session

mcp = FastMCP("kkk-qemu-mcp")


def _bytes_to_payload(data: bytes) -> dict[str, Any]:
    return {
        "text": data.decode("utf-8", errors="replace"),
        "raw_hex": data.hex(),
        "len": len(data),
    }


# ===== QEMU lifecycle =====

@mcp.tool()
def qemu_launch(
    kernel: str | None = None,
    machine: str = "virt",
    smp: int = 1,
    memory: str = "128M",
    bios: str = "default",
    extra_args: list[str] | None = None,
    freeze: bool = True,
    gdb_port: int = 1234,
    qemu_binary: str = "qemu-system-riscv64",
) -> dict:
    """Start qemu-system-riscv64 with a GDB stub on `gdb_port` and serial->file.

    Args:
        kernel: path to the ELF (or raw kernel image) to boot. Optional; omit
            (or pass null) when booting via -bios + -device loader (e.g.
            RustSBI / kos style where firmware and kernel are loaded through
            extra_args as separate `-device loader,file=...,addr=...` entries).
        machine: -machine value (default 'virt').
        smp: -smp count.
        memory: -m value (e.g. "128M", "1G").
        bios: -bios value ("default" loads OpenSBI; pass "none" to skip).
        extra_args: extra raw argv passed to qemu after the standard set.
        freeze: pass -S so the CPU halts at start (typical for OS bringup).
        gdb_port: TCP port for the GDB stub.
        qemu_binary: override the qemu binary name.
    """
    sess = get_session()
    with sess.lock:
        cfg = LaunchConfig(
            kernel=kernel, machine=machine, smp=smp, memory=memory, bios=bios,
            extra_args=list(extra_args or []), freeze=freeze, gdb_port=gdb_port,
            qemu_binary=qemu_binary,
        )
        return sess.qemu.launch(cfg)


@mcp.tool()
def qemu_stop() -> dict:
    """Terminate the running qemu process (and force-kill if needed)."""
    sess = get_session()
    with sess.lock:
        # Best-effort detach gdb first to avoid a stale connection on next launch.
        if sess.gdb.is_attached:
            try:
                sess.gdb.detach()
            except KkkMcpError:
                pass
        return sess.qemu.stop()


@mcp.tool()
def qemu_status() -> dict:
    """Report whether qemu is running, plus pid/uptime/gdb_port."""
    sess = get_session()
    with sess.lock:
        return sess.qemu.status()


# ===== Serial =====

@mcp.tool()
def serial_read(
    offset: int = 0, max_bytes: int = 8192, collapse_repeats: bool = False
) -> dict:
    """Read up to `max_bytes` from the serial log starting at byte `offset`.

    Returns text (utf-8 lossy), raw_hex, len, next_offset, eof, size.
    Use the returned next_offset to keep streaming.

    collapse_repeats: when true, consecutive identical lines in `text` are
    folded into '<line>  [xN]' to save context. raw_hex / len / next_offset /
    size remain in original-byte units, so streaming offsets are unaffected.
    """
    sess = get_session()
    with sess.lock:
        result = sess.serial.read(offset=offset, max_bytes=max_bytes)
    data = result.pop("data")
    payload = _bytes_to_payload(data)
    if collapse_repeats:
        payload["text"] = _collapse_repeats(payload["text"])
    return {**payload, **result}


@mcp.tool()
def serial_clear() -> dict:
    """Truncate the serial log. Returns offsets back to 0."""
    sess = get_session()
    with sess.lock:
        return sess.serial.clear()


@mcp.tool()
def serial_write(
    text: str = "",
    raw_hex: str = "",
    append_newline: bool = True,
) -> dict:
    """Send bytes to the guest's serial input (interactive shell input, etc.).

    Provide exactly one of `text` (utf-8 string) or `raw_hex` (e.g. "0a" for
    LF, "1b5b41" for ESC[A / up arrow). When using `text`, `append_newline`
    appends a single '\\n' (LF, 0x0a) — the typical "press Enter" gesture.
    For `raw_hex`, `append_newline` is ignored.

    Returns: bytes_sent, hex_sent (what actually went on the wire).

    Errors: serial_not_connected (qemu not running), serial_write_failed,
    bad_args (both text and raw_hex empty, or both provided), bad_hex.
    """
    if text and raw_hex:
        raise KkkMcpError("bad_args", "provide either text or raw_hex, not both")
    if not text and not raw_hex:
        raise KkkMcpError("bad_args", "provide text or raw_hex")

    if raw_hex:
        cleaned = raw_hex.replace(" ", "").replace("\n", "")
        try:
            data = bytes.fromhex(cleaned)
        except ValueError as e:
            raise KkkMcpError("bad_hex", f"{e}: {raw_hex!r}") from e
    else:
        payload = text.encode("utf-8")
        data = payload + (b"\n" if append_newline else b"")

    sess = get_session()
    # Do NOT hold sess.lock around the socket write — `wait_for` and other
    # tools should keep working while we type. Serial writer has its own lock.
    n = sess.qemu.write_serial(data)
    return {"bytes_sent": n, "hex_sent": data.hex()}


@mcp.tool()
def serial_grep(
    pattern: str,
    offset: int = 0,
    max_scan_bytes: int = 1_048_576,
    limit: int = 200,
    case_sensitive: bool = False,
    collapse_repeats: bool = True,
) -> dict:
    """Filter serial log lines by Python regex; return last `limit` matches.

    By default consecutive identical matched lines are folded into
    '<line>  [xN]' (set collapse_repeats=false to keep every physical line).

    Args:
        pattern: Python regex (re.IGNORECASE unless case_sensitive=true).
        offset: byte offset into the log to start scanning from (default 0).
        max_scan_bytes: cap how much of the log to read (default 1 MiB,
            max 16 MiB). Set lower when the log is huge and you only want a tail.
        limit: keep the last N matches after collapsing (default 200, max 2000).
        case_sensitive: pass true for case-sensitive matching.
        collapse_repeats: fold adjacent identical lines.

    Returns: matches[{line_no, byte_offset, text}], matched_count (after
    collapse), raw_matched (before collapse), scanned_bytes,
    scan_start_offset, scan_end_offset, size, truncated.
    """
    sess = get_session()
    with sess.lock:
        return sess.serial.grep(
            pattern=pattern,
            offset=offset,
            max_scan_bytes=max_scan_bytes,
            limit=limit,
            case_sensitive=case_sensitive,
            collapse_repeats=collapse_repeats,
        )


@mcp.tool()
def serial_wait_for(
    pattern: str,
    timeout_s: float = 30.0,
    start_offset: int = -1,
    case_sensitive: bool = False,
) -> dict:
    """Block until `pattern` appears in the serial log, or timeout.

    Args:
        pattern: Python regex to search for in each line.
        timeout_s: max wait in seconds (0 < t <= 600).
        start_offset: byte offset to begin watching from. Default -1 means
            "from current EOF" (only future output). Pass 0 to also scan
            existing content.
        case_sensitive: pass true for case-sensitive matching.

    Returns:
        matched=true: reason='matched', line, line_no (relative to scan
            window), byte_offset, next_offset, elapsed_s, size.
        matched=false: reason='timeout', elapsed_s, size.

    Note: this tool intentionally does NOT hold the session lock during its
    poll loop, so concurrent qemu_status / serial_read calls keep working
    while you wait.
    """
    sess = get_session()
    return sess.serial.wait_for(
        pattern=pattern,
        timeout_s=timeout_s,
        start_offset=start_offset,
        case_sensitive=case_sensitive,
    )


# ===== GDB lifecycle =====

@mcp.tool()
def gdb_attach(
    elf: str,
    port: int = 1234,
    arch: str = "riscv:rv64",
    gdb_binary: str | None = None,
) -> dict:
    """Spawn gdb (multiarch by default), load ELF symbols, attach to qemu's stub.

    Args:
        elf: ELF path with DWARF info (used for symbols).
        port: TCP port of the qemu gdb stub.
        arch: GDB architecture string.
        gdb_binary: override gdb binary; defaults to first found of
            gdb-multiarch / riscv64-unknown-elf-gdb / gdb.
    """
    sess = get_session()
    with sess.lock:
        return sess.gdb.attach(elf=elf, port=port, gdb_binary=gdb_binary, arch=arch)


@mcp.tool()
def gdb_detach() -> dict:
    """Disconnect from the remote target and exit the gdb subprocess."""
    sess = get_session()
    with sess.lock:
        return sess.gdb.detach()


# ===== GDB execution =====

@mcp.tool()
def gdb_continue(timeout_s: float = 5.0) -> dict:
    """Resume execution; wait up to `timeout_s` for *stopped, else report running."""
    sess = get_session()
    with sess.lock:
        return sess.gdb.cont(timeout_s=timeout_s)


@mcp.tool()
def gdb_interrupt() -> dict:
    """Interrupt the running target; returns the resulting stop frame if any."""
    sess = get_session()
    with sess.lock:
        return sess.gdb.interrupt()


@mcp.tool()
def gdb_step() -> dict:
    """Source-level step into."""
    sess = get_session()
    with sess.lock:
        return sess.gdb.step()


@mcp.tool()
def gdb_stepi() -> dict:
    """Single instruction step."""
    sess = get_session()
    with sess.lock:
        return sess.gdb.stepi()


# ===== Breakpoints =====

@mcp.tool()
def gdb_break(location: str) -> dict:
    """Insert a breakpoint. `location` accepts symbol, *0xADDR, or file:line."""
    sess = get_session()
    with sess.lock:
        return sess.gdb.break_insert(location)


@mcp.tool()
def gdb_break_clear(num: int) -> dict:
    """Delete breakpoint by number."""
    sess = get_session()
    with sess.lock:
        return sess.gdb.break_delete(num)


@mcp.tool()
def gdb_break_list() -> dict:
    """List all current breakpoints."""
    sess = get_session()
    with sess.lock:
        return sess.gdb.break_list()


# ===== Registers / memory / eval =====

@mcp.tool()
def gdb_read_regs(group: str = "all") -> dict:
    """Read registers. group ∈ {"all", "general", "csr"}.

    "csr" returns RISC-V CSRs (mstatus/mepc/mcause/mtvec/satp/...).
    """
    sess = get_session()
    with sess.lock:
        return sess.gdb.read_regs(group=group)


@mcp.tool()
def gdb_read_mem(addr: str, size: int) -> dict:
    """Read `size` bytes at `addr` (hex/decimal string). Returns hex contents."""
    sess = get_session()
    with sess.lock:
        return sess.gdb.read_mem(addr, size)


@mcp.tool()
def gdb_write_mem(addr: str, hex: str) -> dict:
    """Write hex bytes at `addr`. `hex` must be even-length [0-9a-f]."""
    sess = get_session()
    with sess.lock:
        return sess.gdb.write_mem(addr, hex)


@mcp.tool()
def gdb_eval(expr: str) -> dict:
    """Evaluate a GDB expression (uses ELF symbols)."""
    sess = get_session()
    with sess.lock:
        return sess.gdb.evaluate(expr)


@mcp.tool()
def gdb_backtrace() -> dict:
    """Return the current call stack."""
    sess = get_session()
    with sess.lock:
        return sess.gdb.backtrace()


@mcp.tool()
def gdb_disasm(addr: str, count: int = 10) -> dict:
    """Disassemble `count` instructions starting at `addr`."""
    sess = get_session()
    with sess.lock:
        return sess.gdb.disasm(addr, count=count)
