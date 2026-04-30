"""Process-wide single Session: one QEMU + one GDB.

MVP only handles a single concurrent debug session. Multiplexing is left
to future work (see TODO.md).
"""

from __future__ import annotations

import threading
from pathlib import Path

from .gdb import GdbDriver
from .qemu import QemuProcess
from .serial import SerialReader


class Session:
    def __init__(self, workdir: Path | None = None) -> None:
        self.workdir = (workdir or Path.cwd() / ".qemu-mcp" / "session").resolve()
        self.workdir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.qemu = QemuProcess(self.workdir)
        self.serial = SerialReader(self.qemu.serial_log)
        self.gdb = GdbDriver()


# Process-global singleton, lazy.
_singleton: Session | None = None
_singleton_lock = threading.Lock()


def get_session() -> Session:
    global _singleton
    if _singleton is None:
        with _singleton_lock:
            if _singleton is None:
                _singleton = Session()
    return _singleton
