"""Pengendali siklus hidup di latar depan yang dipindahkan dari skrip eksekutif."""

from __future__ import annotations

import atexit
import signal
import sys

from ..model.state import state
from ..view.console import err, log


def _on_signal(signum, frame):
    """Pengendali sinyal: hentikan hanya layanan proyek ini, lalu keluar."""
    # Diimpor secara malas agar modul layanan bebas dari impor melingkar.
    from ..services.dnsmasq import kill_all_dnsmasq
    from ..services.proxy_dhcp import stop_proxy_dhcp

    if state.shutting_down:
        return
    state.shutting_down = True
    sig_name = signal.Signals(signum).name if hasattr(signal, "Signals") else str(signum)
    print(f"\n[!] Menerima {sig_name} - menghentikan dnsmasq + ProxyDHCP proyek dan keluar...", flush=True)
    try:
        stop_proxy_dhcp()
    except Exception as e:
        print(f"[x] Pembersihan ProxyDHCP saat sinyal gagal: {e}", flush=True)
    try:
        kill_all_dnsmasq(verbose=True)
    except Exception as e:
        print(f"[x] Pembersihan saat sinyal gagal: {e}", flush=True)
    # Keluar dengan 128+signum, seperti kematian normal karena sinyal, atau 130 untuk Ctrl+C
    if signum == signal.SIGINT:
        raise KeyboardInterrupt()
    sys.exit(128 + signum)


def install_signal_handlers() -> None:
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT):
        try:
            signal.signal(sig, _on_signal)
        except Exception:
            pass


def _atexit_cleanup() -> None:
    """Upaya terakhir: jika skrip gagal/keluar tak terduga, hentikan sisa proses."""
    from ..services.dnsmasq import kill_all_dnsmasq
    from ..services.proxy_dhcp import stop_proxy_dhcp

    if state.cleanup_done:
        return
    state.cleanup_done = True
    try:
        # --status dan --help tidak boleh menghentikan server yang sedang berjalan.
        if "--status" in sys.argv or "--help" in sys.argv or "-h" in sys.argv:
            return
        stop_proxy_dhcp()
        kill_all_dnsmasq(verbose=False)
    except Exception:
        pass


def register_atexit_cleanup() -> None:
    atexit.register(_atexit_cleanup)


__all__ = [
    "install_signal_handlers",
    "register_atexit_cleanup",
    "_on_signal",
    "_atexit_cleanup",
]
