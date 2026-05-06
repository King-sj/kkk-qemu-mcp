"""QEMU subprocess wrapper.

Runs `qemu-system-riscv64` (default) with a TCP gdbstub on :1234 and the
guest serial port connected over a TCP chardev socket. A background reader
thread mirrors socket bytes into `serial.log` so the existing offset-based
SerialReader interface keeps working, while a SerialWriter sends bytes the
other direction (to support interactive shell input).
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import threading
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


def _find_free_port() -> int:
    """Bind to port 0 to let the kernel pick a free TCP port, then release."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
    finally:
        s.close()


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
        # Bidirectional serial transport
        self._serial_port: int | None = None
        self._serial_sock: socket.socket | None = None
        self._serial_lock = threading.Lock()
        self._reader_thread: threading.Thread | None = None
        self._reader_stop = threading.Event()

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

        # Pick a TCP port for the bidirectional serial chardev. QEMU listens,
        # we connect right after launch and pump bytes into serial.log.
        self._serial_port = _find_free_port()

        argv = [
            binary,
            "-machine", cfg.machine,
            "-smp", str(cfg.smp),
            "-m", cfg.memory,
            "-bios", cfg.bios,
            *(["-kernel", str(kernel_path)] if kernel_path else []),
            "-nographic",
            "-chardev", f"socket,id=ser0,host=127.0.0.1,port={self._serial_port},server=on,wait=off,nodelay=on",
            "-serial", "chardev:ser0",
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

        # Connect to QEMU's serial chardev TCP server. QEMU starts listening
        # quickly after spawn, but allow a few hundred ms of retry just in case.
        sock: socket.socket | None = None
        connect_err: Exception | None = None
        deadline = time.time() + 3.0
        while time.time() < deadline:
            try:
                sock = socket.create_connection(
                    ("127.0.0.1", self._serial_port), timeout=0.5
                )
                break
            except OSError as e:
                connect_err = e
                time.sleep(0.05)
        if sock is None:
            self._proc.terminate()
            self._proc = None
            raise KkkMcpError(
                "serial_connect_failed",
                f"could not connect to qemu serial socket on 127.0.0.1:{self._serial_port}: {connect_err}",
            )
        sock.settimeout(None)  # blocking; reader thread parks in recv()
        self._serial_sock = sock
        self._reader_stop.clear()
        self._reader_thread = threading.Thread(
            target=self._reader_loop, name="qemu-serial-reader", daemon=True
        )
        self._reader_thread.start()

        self._cfg = cfg
        self._started_at = time.time()
        return {
            "pid": self._proc.pid,
            "gdb_port": cfg.gdb_port,
            "serial_log_path": str(self.serial_log),
            "serial_port": self._serial_port,
            "workdir": str(self.workdir),
            "argv": argv,
        }

    def _reader_loop(self) -> None:
        """Pump bytes from QEMU serial socket to serial.log file."""
        try:
            log_fp = open(self.serial_log, "ab")
        except OSError:
            return
        try:
            sock = self._serial_sock
            if sock is None:
                return
            while not self._reader_stop.is_set():
                try:
                    data = sock.recv(4096)
                except OSError:
                    break
                if not data:
                    break
                try:
                    log_fp.write(data)
                    log_fp.flush()
                except OSError:
                    break
        finally:
            try:
                log_fp.close()
            except Exception:
                pass

    def write_serial(self, data: bytes) -> int:
        """Send `data` to the guest's serial input. Returns bytes sent."""
        if not self._serial_sock:
            raise KkkMcpError("serial_not_connected", "qemu is not running or serial socket missing")
        with self._serial_lock:
            try:
                self._serial_sock.sendall(data)
            except OSError as e:
                raise KkkMcpError("serial_write_failed", str(e)) from e
        return len(data)

    def stop(self) -> dict:
        if not self._proc:
            return {"ok": True, "note": "not running"}
        # Tear down serial bookkeeping so reader thread exits cleanly.
        self._reader_stop.set()
        if self._serial_sock:
            try:
                self._serial_sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                self._serial_sock.close()
            except OSError:
                pass
            self._serial_sock = None
        if self._reader_thread:
            self._reader_thread.join(timeout=1.0)
            self._reader_thread = None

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
        self._serial_port = None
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
                "serial_port": self._serial_port,
            }
        # exited
        return {"running": False, "returncode": rc, "pid": self._proc.pid}

    @property
    def is_running(self) -> bool:
        return bool(self._proc and self._proc.poll() is None)

    @property
    def gdb_port(self) -> int:
        return self._cfg.gdb_port if self._cfg else DEFAULT_GDB_PORT
