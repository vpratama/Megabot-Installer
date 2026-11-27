"""Pembantu sistem kecil yang tidak termasuk layanan boot tertentu."""

from __future__ import annotations

import ipaddress
import os
import shutil
import socket
import sys
from pathlib import Path

from .constants import PROJECT_DIR
from ..view.console import err, log, run, warn


def require_root() -> None:
    if os.geteuid() != 0:
        err("Jalankan sebagai root: sudo python3 netboot.py ...")
        sys.exit(1)


def script_dir() -> Path:
    """Direktori akar proyek.

    Skrip monolitik lama memakai Path(__file__).resolve().parent di sini. Kini
    kode berada di dalam netboot/, sehingga akar proyek diambil dari constants.
    """
    return PROJECT_DIR


def detect_interface_ip(preferred_iface):
    """Mengembalikan (iface, server_ip, network_address)."""
    if preferred_iface:
        out = run(["ip", "-4", "addr", "show", "dev", preferred_iface], capture=True)
        for line in out.splitlines():
            line = line.strip()
            if line.startswith("inet "):
                cidr = line.split()[1]
                iface_ip = ipaddress.IPv4Interface(cidr)
                return preferred_iface, str(iface_ip.ip), str(iface_ip.network.network_address)
        err(f"Antarmuka {preferred_iface} tidak memiliki alamat IPv4")
        sys.exit(1)
    try:
        out = run(["ip", "-4", "route", "show", "default"], capture=True)
        iface = out.split("dev")[1].split()[0]
        return detect_interface_ip(iface)
    except Exception:
        pass
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        out = run(["ip", "-4", "addr", "show"], capture=True)
        cur_iface = ""
        for line in out.splitlines():
            if ": " in line and "mtu" in line:
                cur_iface = line.split(":")[1].strip().split("@")[0]
            if f"inet {ip}/" in line:
                cidr = line.strip().split()[1]
                net = ipaddress.IPv4Interface(cidr).network
                return cur_iface, ip, str(net.network_address)
    finally:
        s.close()
    err("Gagal mendeteksi antarmuka/IP otomatis. Gunakan --interface dan --server-ip")
    sys.exit(1)


def install_deps(skip: bool):
    if skip:
        log("Melewati instalasi apt (--no-install)")
        return
    if shutil.which("apt-get"):
        log("Memasang dnsmasq + curl...")
        run(["apt-get", "update"])
        run(["apt-get", "install", "-y", "dnsmasq", "curl", "iproute2"])
    else:
        warn("apt-get tidak ditemukan. Pasang secara manual: dnsmasq, curl, iproute2")


def filesystem_ids(path: Path) -> tuple[int, int]:
    """Mengembalikan uid/gid pemilik path (untuk pengguna penurunan dnsmasq)."""
    for candidate in (path, script_dir()):
        try:
            st = candidate.stat()
            return st.st_uid, st.st_gid
        except Exception:
            continue
    return os.getuid(), os.getgid()


def filesystem_user(path: Path) -> str:
    """Mengembalikan pengguna Unix pemilik path (untuk pengguna penurunan dnsmasq)."""
    import pwd
    uid, _ = filesystem_ids(path)
    try:
        return pwd.getpwuid(uid).pw_name
    except Exception:
        return "nobody"


__all__ = [
    "require_root",
    "script_dir",
    "detect_interface_ip",
    "install_deps",
    "filesystem_ids",
    "filesystem_user",
]
