#!/usr/bin/env python3
"""
Netboot Debian Bookworm untuk BIOS lama - ProxyDHCP + TFTP

Hanya titik masuk yang dapat dieksekusi. Seluruh perilaku ada di paket ``netboot``:
  - ``netboot.presenter.controller`` menghubungkan CLI dan siklus hidup di latar depan
  - ``netboot.services.proxy_dhcp`` menyadap DHCP pasif dan menjawab klien Etherboot/Patrolbot serta PXE biasa
  - ``netboot.services.dnsmasq`` mengelola proses dnsmasq hanya TFTP
  - ``netboot.model.assets`` / ``netboot.model.menu`` menyiapkan berkas boot dan konfigurasi

DHCP eksternal tetap menjadi otoritas. PXELINUX adalah NBP yang benar-benar dipakai,
dengan berkas iPXE tetap disimpan sebagai aset proyek. Aset boot berada langsung di
akar proyek (pxelinux.0, pxelinux.cfg/default, memdisk, wallpaper, dan modul .c32);
folder boot/ sudah tidak ada. Semua berkas, konfigurasi, log, dan PID proyek tetap
berada di direktori proyek ini.
"""

from __future__ import annotations

import sys

from netboot.presenter.controller import main
from netboot.services.dnsmasq import kill_all_dnsmasq


if __name__ == "__main__":
    try:
        sys.exit(main() or 0)
    except KeyboardInterrupt:
        # atexit + pengendali sinyal telah menghentikan dnsmasq
        try:
            kill_all_dnsmasq(verbose=True)
        except Exception:
            pass
        sys.exit(1)
