"""QEMU subprocess wrapper.

Runs `qemu-system-riscv64` (default) with a TCP gdbstub on :1234 and the
guest serial port redirected to a file under the session workdir, so the
SerialReader can do simple offset-based incremental reads.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from .errors import KkkMcpError

DEFAULT_QEMU_BINARY = "qemu-system-riscv64"
DEFAULT_GDB_PORT = 1234


@dataclass
class LaunchConfig:
    kernel: str | None = None
    machine: str = "virt"
    smp: int = 1
    memory: str = "128M"
    bios: str = "default"
    extra_args: list[str] = field(default_factory=list)
    freeze: bool = True  # -S, halt CPU at start
    gdb_port: int = DEFAULT_GDB_PORT
    qemu_binary: str = DEFAULT_QEMU_BINARY


class QemuProcess:
    """Owns a single qemu-system-* child process.

    Single-instance per Session. State transitions:
        idle  -> running   (launch)
        running -> dead    (qemu exits or stop())
    """

    def __init__(self, workdir: Path) -> None:
        self.workdir = workdir
        self.workdir.mkdir(parents=True, exist_ok=True)
        self.serial_log = self.workdir / "serial.log"
        self._proc: subprocess.Popen | None = None
        self._cfg: LaunchConfig | None = None
        self._started_at: float | None = None

    # ----- lifecycle -----

    def launch(self, cfg: LaunchConfig) -> dict:
        if self._proc and self._proc.poll() is None:
            raise KkkMcpError("qemu_already_running", f"pid={self._proc.pid}")

        binary = shutil.which(cfg.qemu_binary)
        if not binary:
            raise KkkMcpError(
                "qemu_not_found",
                f"{cfg.qemu_binary} not in PATH. Install QEMU and add it to PATH.",
            )

        kernel_path: Path | None = None
        if cfg.kernel is not None:
            kernel_path = Path(cfg.kernel).expanduser().resolve()
            if not kernel_path.is_file():
                raise KkkMcpError("kernel_not_found", str(kernel_path))

        # Truncate serial log so reads start at offset 0.
        self.serial_log.write_bytes(b"")

        argv = [
            binary,
            "-machine", cfg.machine,
            "-smp", str(cfg.smp),
            "-m", cfg.memory,
            "-bios", cfg.bios,
            *(["-kernel", str(kernel_path)] if kernel_path else []),
            "-nographic",
            "-serial", f"file:{self.serial_log}",
            "-gdb", f"tcp::{cfg.gdb_port}",
            *(["-S"] if cfg.freeze else []),
            *cfg.extra_args,
        ]

        popen_kwargs: dict = {
            "cwd": str(self.workdir),
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.PIPE,
        }
        if sys.platform == "win32":
            popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP

        try:
            self._proc = subprocess.Popen(argv, **popen_kwargs)
        except OSError as e:
            raise KkkMcpError("qemu_spawn_failed", str(e)) from e

        # Brief settle: if qemu died immediately (bad args), surface stderr.
        time.sleep(0.2)
        if self._proc.poll() is not None:
            err = ""
            if self._proc.stderr:
                try:
                    err = self._proc.stderr.read().decode("utf-8", "replace")
                except Exception:
                    err = "<stderr unreadable>"
            self._proc = None
            raise KkkMcpError("qemu_exited_early", err.strip() or "no stderr")

        self._cfg = cfg
        self._started_at = time.time()
        return {
            "pid": self._proc.pid,
            "gdb_port": cfg.gdb_port,
            "serial_log_path": str(self.serial_log),
            "workdir": str(self.workdir),
            "argv": argv,
        }

    def stop(self) -> dict:
        if not self._proc:
            return {"ok": True, "note": "not running"}
        if self._proc.poll() is None:
            try:
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
                    self._proc.wait(timeout=3)
            except Exception as e:
                raise KkkMcpError("qemu_stop_failed", str(e)) from e
        rc = self._proc.returncode
        self._proc = None
        self._started_at = None
        return {"ok": True, "returncode": rc}

    def status(self) -> dict:
        if not self._proc:
            return {"running": False}
        rc = self._proc.poll()
        if rc is None:
            return {
                "running": True,
                "pid": self._proc.pid,
                "uptime_s": round(time.time() - (self._started_at or time.time()), 2),
                "gdb_port": self._cfg.gdb_port if self._cfg else None,
            }
        # exited
        return {"running": False, "returncode": rc, "pid": self._proc.pid}

    @property
    def is_running(self) -> bool:
        return bool(self._proc and self._proc.poll() is None)

    @property
    def gdb_port(self) -> int:
        return self._cfg.gdb_port if self._cfg else DEFAULT_GDB_PORT
