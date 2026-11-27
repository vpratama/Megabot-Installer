"""Paket aplikasi Netboot, diatur dengan pola Model-View-Presenter.

Skrip eksekutif ``netboot.py`` sengaja dibuat tipis; seluruh implementasi ada
di paket ini. Jalur boot diturunkan dari induk paket sehingga direktori proyek
tetap menjadi akar TFTP setelah pemindahan kode ke dalam ``netboot/``.

Susunan:
  model/      konstanta, keadaan, aset boot, generator menu/konfigurasi, pembantu
  view/       lapisan keluaran konsol
  presenter/  pengontrol CLI dan pengendali siklus hidup di latar depan
  services/   responder ProxyDHCP dan proses dnsmasq hanya TFTP
"""

__all__ = []
