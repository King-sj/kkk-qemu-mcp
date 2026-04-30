"""GDB driver via pygdbmi (GDB/MI3 over a local gdb subprocess).

We let GDB do the heavy lifting (RSP, DWARF, symbol resolution) and just
expose the MI commands we need.

Tested against `gdb-multiarch` and `riscv64-unknown-elf-gdb`. The user can
override the binary via env `KKK_QEMU_MCP_GDB` or via the `gdb_attach` tool
arguments (TODO).
"""

from __future__ import annotations

import os
import shutil
import signal
from pathlib import Path
from typing import Any

from pygdbmi.gdbcontroller import GdbController

from .errors import KkkMcpError

# Common RISC-V CSRs we surface in `gdb_read_regs(group="csr")`.
# Names match what GDB's RISC-V target reports.
RISCV_CSRS = (
    "mstatus", "misa", "medeleg", "mideleg", "mie", "mtvec", "mepc",
    "mcause", "mtval", "mip", "mscratch", "satp", "sstatus", "sie", "stvec",
    "sscratch", "sepc", "scause", "stval", "sip", "mhartid", "mvendorid",
    "marchid", "mimpid",
)

DEFAULT_GDB_CANDIDATES = (
    "gdb-multiarch",
    "riscv64-unknown-elf-gdb",
    "riscv64-elf-gdb",
    "riscv64-linux-gnu-gdb",
    "gdb",
)


def _find_gdb(explicit: str | None = None) -> str:
    if explicit:
        path = shutil.which(explicit)
        if not path:
            raise KkkMcpError("gdb_not_found", f"{explicit} not in PATH")
        return path
    env = os.environ.get("KKK_QEMU_MCP_GDB")
    if env:
        path = shutil.which(env)
        if not path:
            raise KkkMcpError("gdb_not_found", f"KKK_QEMU_MCP_GDB={env} not in PATH")
        return path
    for cand in DEFAULT_GDB_CANDIDATES:
        path = shutil.which(cand)
        if path:
            return path
    raise KkkMcpError(
        "gdb_not_found",
        "No gdb found. Install gdb-multiarch or riscv64-unknown-elf-gdb, "
        "or set KKK_QEMU_MCP_GDB.",
    )


class GdbDriver:
    """Single GDB/MI session attached to one remote target."""

    def __init__(self) -> None:
        self._ctl: GdbController | None = None
        self._reg_names: list[str] | None = None  # index = register number
        self._arch: str | None = None
        self._elf: str | None = None

    # ----- lifecycle -----

    def attach(self, elf: str, port: int = 1234, gdb_binary: str | None = None,
               arch: str = "riscv:rv64") -> dict:
        if self._ctl is not None:
            raise KkkMcpError("gdb_already_attached", "call gdb_detach first")
        binary = _find_gdb(gdb_binary)
        elf_path = Path(elf).expanduser().resolve()
        if not elf_path.is_file():
            raise KkkMcpError("elf_not_found", str(elf_path))

        self._ctl = GdbController(
            command=[binary, "--nx", "--quiet", "--interpreter=mi3"]
        )
        try:
            self._run(f"-gdb-set architecture {arch}")
            self._run("-gdb-set confirm off")
            self._run("-gdb-set pagination off")
            # Async mode is required so -exec-interrupt works while target runs.
            # Some gdb builds need it set BEFORE target-select.
            try:
                self._run("-gdb-set mi-async on")
            except KkkMcpError:
                self._run("-gdb-set target-async on")  # legacy alias
            self._run(f"-file-exec-and-symbols {self._mi_str(str(elf_path))}")
            self._run(f"-target-select remote :{port}", timeout=10)
        except KkkMcpError:
            self._safe_exit()
            raise

        self._elf = str(elf_path)
        self._arch = arch
        self._reg_names = None  # lazy
        return {"ok": True, "arch": arch, "elf": str(elf_path), "port": port}

    def detach(self) -> dict:
        if self._ctl is None:
            return {"ok": True, "note": "not attached"}
        try:
            self._run("-target-disconnect", timeout=2)
        except KkkMcpError:
            pass  # best effort
        self._safe_exit()
        return {"ok": True}

    def _safe_exit(self) -> None:
        if self._ctl is not None:
            try:
                self._ctl.exit()
            except Exception:
                pass
        self._ctl = None
        self._reg_names = None
        self._arch = None
        self._elf = None

    @property
    def is_attached(self) -> bool:
        return self._ctl is not None

    # ----- raw MI helper -----

    def _ctl_or_raise(self) -> GdbController:
        if self._ctl is None:
            raise KkkMcpError("gdb_not_attached", "call gdb_attach first")
        return self._ctl

    @staticmethod
    def _mi_str(s: str) -> str:
        # MI string literal: quote and escape backslashes/quotes.
        return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'

    def _run(self, mi_cmd: str, timeout: float = 5.0) -> dict[str, Any]:
        ctl = self._ctl_or_raise()
        try:
            responses = ctl.write(mi_cmd, timeout_sec=timeout,
                                  raise_error_on_timeout=False)
        except Exception as e:
            raise KkkMcpError("gdb_write_failed", f"{mi_cmd!r}: {e}") from e
        result = self._find_result(responses)
        if result is None:
            raise KkkMcpError(
                "gdb_no_result", f"no result record for {mi_cmd!r}"
            )
        if result.get("message") == "error":
            payload = result.get("payload") or {}
            msg = payload.get("msg") if isinstance(payload, dict) else str(payload)
            raise KkkMcpError("gdb_error", f"{mi_cmd}: {msg}")
        return result.get("payload") or {}

    @staticmethod
    def _find_result(responses: list[dict]) -> dict | None:
        for r in reversed(responses):
            if r.get("type") == "result":
                return r
        return None

    def _wait_stopped(self, timeout_s: float) -> dict | None:
        """After -exec-continue/step, drain notify records until *stopped."""
        ctl = self._ctl_or_raise()
        deadline = timeout_s
        # We poll in small chunks so we can return quickly when stopped fires.
        slice_s = 0.2
        elapsed = 0.0
        while elapsed < deadline:
            try:
                resps = ctl.get_gdb_response(
                    timeout_sec=slice_s, raise_error_on_timeout=False
                )
            except Exception as e:
                raise KkkMcpError("gdb_read_failed", str(e)) from e
            for r in resps:
                if r.get("type") == "notify" and r.get("message") == "stopped":
                    return r.get("payload") or {}
            elapsed += slice_s
        return None

    # ----- execution -----

    def cont(self, timeout_s: float = 5.0) -> dict:
        self._run("-exec-continue")
        stopped = self._wait_stopped(timeout_s)
        if stopped is None:
            return {"running": True, "note": "still running after timeout"}
        return self._format_stop(stopped)

    def interrupt(self) -> dict:
        # MI background interrupt; safe whether running or stopped.
        try:
            self._run("-exec-interrupt --all")
        except KkkMcpError:
            # Fallback 1: send SIGINT to the gdb subprocess (gdb forwards it
            # to the inferior / breaks out of "target remote" wait).
            ctl = self._ctl_or_raise()
            sent = False
            for attr in ("gdb_process", "_gdb_process"):
                proc = getattr(ctl, attr, None)
                if proc is not None and getattr(proc, "pid", None):
                    try:
                        if os.name == "nt":
                            proc.send_signal(signal.CTRL_BREAK_EVENT)
                        else:
                            proc.send_signal(signal.SIGINT)
                        sent = True
                        break
                    except Exception:
                        continue
            if not sent:
                raise KkkMcpError(
                    "gdb_interrupt_failed",
                    "could not deliver interrupt (no gdb_process attr found)",
                )
        # After interrupt GDB emits *stopped asynchronously.
        stopped = self._wait_stopped(timeout_s=2.0)
        if stopped is None:
            return {"ok": True, "note": "interrupt sent, *stopped not seen"}
        return {"ok": True, **self._format_stop(stopped)}

    def step(self) -> dict:
        self._run("-exec-step")
        stopped = self._wait_stopped(timeout_s=5.0)
        if stopped is None:
            raise KkkMcpError("gdb_step_no_stop", "step did not produce *stopped")
        return self._format_stop(stopped)

    def stepi(self) -> dict:
        self._run("-exec-step-instruction")
        stopped = self._wait_stopped(timeout_s=5.0)
        if stopped is None:
            raise KkkMcpError("gdb_step_no_stop", "stepi did not produce *stopped")
        return self._format_stop(stopped)

    @staticmethod
    def _format_stop(payload: dict) -> dict:
        frame = payload.get("frame") or {}
        return {
            "running": False,
            "stop_reason": payload.get("reason"),
            "pc": frame.get("addr"),
            "func": frame.get("func"),
            "file": frame.get("file"),
            "line": frame.get("line"),
            "frame": frame,
        }

    # ----- breakpoints -----

    def break_insert(self, location: str) -> dict:
        # Use -f to allow pending breakpoints (e.g. before module loads).
        payload = self._run(f"-break-insert -f {self._mi_str(location)}")
        bp = payload.get("bkpt") or {}
        return {
            "number": bp.get("number"),
            "addr": bp.get("addr"),
            "func": bp.get("func"),
            "file": bp.get("file"),
            "line": bp.get("line"),
            "raw": bp,
        }

    def break_delete(self, num: int | str) -> dict:
        self._run(f"-break-delete {num}")
        return {"ok": True, "number": str(num)}

    def break_list(self) -> dict:
        payload = self._run("-break-list")
        table = payload.get("BreakpointTable") or {}
        body = table.get("body") or []
        # body is a list of {bkpt: {...}} entries in pygdbmi parsing.
        items = []
        for entry in body:
            if isinstance(entry, dict):
                bp = entry.get("bkpt") or entry
                items.append({
                    "number": bp.get("number"),
                    "addr": bp.get("addr"),
                    "func": bp.get("func"),
                    "file": bp.get("file"),
                    "line": bp.get("line"),
                    "enabled": bp.get("enabled"),
                })
        return {"breakpoints": items}

    # ----- registers -----

    def _ensure_reg_names(self) -> list[str]:
        if self._reg_names is not None:
            return self._reg_names
        payload = self._run("-data-list-register-names")
        names = payload.get("register-names") or []
        self._reg_names = list(names)
        return self._reg_names

    def read_regs(self, group: str = "all") -> dict:
        names = self._ensure_reg_names()
        if group == "all":
            wanted_idx: list[int] | None = None  # all
        elif group == "general":
            wanted_idx = []
            for i, n in enumerate(names):
                if not n:
                    continue
                if n in ("pc",) or n.startswith("x") or n in (
                    "ra", "sp", "gp", "tp", "fp",
                ) or (len(n) <= 4 and (n.startswith("a") or n.startswith("s") or n.startswith("t"))):
                    wanted_idx.append(i)
        elif group == "csr":
            csr_set = set(RISCV_CSRS)
            wanted_idx = [i for i, n in enumerate(names) if n in csr_set]
        else:
            raise KkkMcpError("bad_group", f"unknown group: {group}")

        if wanted_idx == []:
            return {"registers": {}}
        cmd = "-data-list-register-values x"
        if wanted_idx is not None:
            cmd += " " + " ".join(str(i) for i in wanted_idx)
        payload = self._run(cmd)
        values = payload.get("register-values") or []
        out: dict[str, str] = {}
        for v in values:
            try:
                idx = int(v.get("number"))
            except (TypeError, ValueError):
                continue
            if 0 <= idx < len(names):
                out[names[idx]] = v.get("value")
        return {"registers": out}

    # ----- memory -----

    def read_mem(self, addr: int | str, size: int) -> dict:
        addr_s = addr if isinstance(addr, str) else hex(addr)
        if size <= 0 or size > 1_048_576:
            raise KkkMcpError("bad_size", f"size 1..1048576, got {size}")
        payload = self._run(f"-data-read-memory-bytes {addr_s} {size}")
        memory = payload.get("memory") or []
        if not memory:
            return {"addr": addr_s, "hex": "", "size": 0}
        chunk = memory[0]
        return {
            "addr": chunk.get("begin", addr_s),
            "hex": chunk.get("contents", ""),
            "size": size,
        }

    def write_mem(self, addr: int | str, hex_str: str) -> dict:
        addr_s = addr if isinstance(addr, str) else hex(addr)
        h = hex_str.strip().replace(" ", "")
        if len(h) % 2 != 0 or any(c not in "0123456789abcdefABCDEF" for c in h):
            raise KkkMcpError("bad_hex", "hex must be even-length [0-9a-f]")
        self._run(f"-data-write-memory-bytes {addr_s} {self._mi_str(h)}")
        return {"ok": True, "addr": addr_s, "bytes": len(h) // 2}

    # ----- misc -----

    def evaluate(self, expr: str) -> dict:
        payload = self._run(f"-data-evaluate-expression {self._mi_str(expr)}")
        return {"value": payload.get("value")}

    def backtrace(self) -> dict:
        payload = self._run("-stack-list-frames")
        return {"frames": payload.get("stack") or []}

    def disasm(self, addr: int | str, count: int = 10) -> dict:
        # -data-disassemble needs a range: use -s addr -e addr+count*4 -- 0
        if isinstance(addr, str):
            try:
                start = int(addr, 0)
            except ValueError:
                raise KkkMcpError("bad_addr", addr)
        else:
            start = addr
        end = start + count * 4
        payload = self._run(
            f"-data-disassemble -s {hex(start)} -e {hex(end)} -- 0"
        )
        return {"asm": payload.get("asm_insns") or []}
