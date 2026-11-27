"""Lapisan model: keadaan siklus hidup di latar depan yang dapat berubah."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class RuntimeState:
    """Keadaan yang sebelumnya disimpan di variabel global netboot.py."""

    child_proc: Any | None = None
    proxy_dhcp: Any | None = None
    shutting_down: bool = False
    cleanup_done: bool = False
    conf_path: Path | None = None


state = RuntimeState()

__all__ = ["RuntimeState", "state"]
