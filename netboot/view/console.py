"""Lapisan view: satu-satunya tempat yang mengelola keluaran untuk pengguna."""

from __future__ import annotations

import subprocess
import sys
from typing import Iterable


class ConsoleView:
    """Mempertahankan perilaku stdout/stderr skrip awal."""

    def log(self, msg: str) -> None:
        print(f"[+] {msg}")

    def warn(self, msg: str) -> None:
        print(f"[!] {msg}")

    def err(self, msg: str) -> None:
        print(f"[x] {msg}", file=sys.stderr)

    def command(self, cmd: Iterable[object]) -> str:
        return " ".join(str(c) for c in cmd)

    def run(self, cmd, check: bool = True, capture: bool = False):
        print(f"  $ {self.command(cmd)}")
        result = subprocess.run(cmd, check=check, capture_output=capture, text=True)
        return result.stdout if capture else result


view = ConsoleView()


def log(msg: str) -> None:
    view.log(msg)


def warn(msg: str) -> None:
    view.warn(msg)


def err(msg: str) -> None:
    view.err(msg)


def run(cmd, check: bool = True, capture: bool = False):
    return view.run(cmd, check=check, capture=capture)


__all__ = ["ConsoleView", "view", "log", "warn", "err", "run"]
