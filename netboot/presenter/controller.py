"""Pengontrol aplikasi: penghubung CLI dan siklus hidup netboot di latar depan."""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

from ..model.assets import (
    copy_boot_assets_to_script_dir,
    discover_iso_files,
    ensure_memdisk,
    ensure_pxelinux_files,
    install_logo,
    prepare_grub_background,
    read_bmp_dimensions,
)
from ..model.constants import (
    DEFAULT_CONSOLE_HEIGHT,
    DEFAULT_CONSOLE_WIDTH,
    DEFAULT_DNSMASQ_CONF,
    DEFAULT_TFTP_ROOT,
    DNSMASQ_DIR_ABS,
    GRUB_BACKGROUND,
    GRUB_MENU_MARGINS,
    ISO_DIR,
    MEMDISK_TFTP,
    PXELINUX_CONFIG,
    PXELINUX_LOADER,
)
from ..services.dnsmasq import (
    do_cleanup,
    get_dnsmasq_pids,
    kill_all_dnsmasq,
    prepare_local_tftp_root,
    resolve_dnsmasq_bin,
    run_dnsmasq_foreground,
    show_status,
)
from .lifecycle import install_signal_handlers, register_atexit_cleanup
from ..model.menu import write_boot_ipxe, write_dnsmasq_conf, write_pxelinux_config
from ..services.proxy_dhcp import start_proxy_dhcp, stop_proxy_dhcp
from ..model.state import state
from ..model.utils import detect_interface_ip, install_deps, require_root, script_dir
from ..view.console import err, log, run

class NetbootController:
    """Pengontrol MVP: menerima input CLI dan mengoordinasikan model/view/layanan."""

    def run(self):
            ap = argparse.ArgumentParser(description="Netboot PXELINUX bergaya GRUB untuk Debian Bookworm lewat ProxyDHCP dalam skrip + dnsmasq TFTP (BIOS lama)")
            ap.add_argument("--interface", help="Antarmuka LAN, mis. eth0, enp0s3 (terdeteksi otomatis jika tidak diberikan)")
            ap.add_argument("--server-ip", help="IP server ini (terdeteksi otomatis jika tidak diberikan)")
            ap.add_argument("--dhcp-authoritative", action="store_true",
                            help="Hanya katup darurat: jalankan dnsmasq sebagai DHCP + TFTP penuh. "
                                 "Jangan dipakai saat ada otoritas DHCP lain. "
                                 "Mode bawaan di sini memakai ProxyDHCP dalam skrip + dnsmasq hanya TFTP.")
            ap.add_argument("--tftp-root", default=str(DEFAULT_TFTP_ROOT), help="Akar TFTP (bawaan: direktori proyek ini)")
            ap.add_argument("--dnsmasq-conf", default=None, help="Jalur konfigurasi dnsmasq (bawaan: ./dnsmasq/dnsmasq-ipxe.conf di direktori proyek ini)")
            ap.add_argument("--dnsmasq-bin", default=None, help="Jalur biner dnsmasq (bawaan: /usr/bin/dnsmasq sistem jika ada, lalu ./dnsmasq / ./dnsmasqs di direktori skrip, lalu PATH)")
            ap.add_argument("--kernel-params", default="vga=788 --- quiet", help="Argumen cmdline kernel tambahan untuk installer")
            ap.add_argument("--menu-timeout", type=int, default=10000, help="Batas waktu menu dalam ms sebelum boot otomatis ke pilihan bawaan (bawaan 10000 = 10 dtk)")
            ap.add_argument("--menu-default", default="local", choices=["local", "debian"], help="Pilihan bawaan menu saat batas waktu habis: local=harddisk (aman), debian=entri ISO pertama yang ditemukan")
            ap.add_argument("--logo", default=None, help="Jalur ke logo.bmp (bawaan: deteksi otomatis ./logo.bmp di akar proyek ini)")
            ap.add_argument("--no-logo", action="store_true", help="Nonaktifkan latar logo.bmp/PNG")
            ap.add_argument("--generate-logo", action="store_true", help="Buat logo.bmp placeholder di akar proyek jika tidak ditemukan (disesuaikan dengan ukuran konsol)")
            ap.add_argument("--console-width", type=int, default=DEFAULT_CONSOLE_WIDTH, help=f"Lebar framebuffer untuk grub-menu.png (bawaan: {DEFAULT_CONSOLE_WIDTH}, target layar lebar)")
            ap.add_argument("--console-height", type=int, default=DEFAULT_CONSOLE_HEIGHT, help=f"Tinggi framebuffer untuk grub-menu.png (bawaan: {DEFAULT_CONSOLE_HEIGHT}, target layar lebar)")
            ap.add_argument("--no-install", action="store_true", help="Lewati pemasangan dnsmasq lewat apt")
            ap.add_argument("--status", action="store_true", help="Tampilkan status saja")
            ap.add_argument("--cleanup", action="store_true", help="Hentikan dnsmasq dan hapus berkas konfigurasi/runtime yang dibuat (aset boot tetap disimpan)")
            args = ap.parse_args()

            # Siklus hidup di latar depan: daftarkan pembersihan saat kegagalan/keluar (kecuali --status)
            if not args.status:
                register_atexit_cleanup()
                install_signal_handlers()

            # Biner, konfigurasi, akar TFTP, PID, dan log semuanya tetap di direktori proyek ini.
            dnsmasq_bin, is_local_dnsmasq = resolve_dnsmasq_bin(args.dnsmasq_bin)
            conf_path = Path(args.dnsmasq_conf).expanduser().resolve() if args.dnsmasq_conf else DEFAULT_DNSMASQ_CONF
            state.conf_path = conf_path
            tftp_root = Path(args.tftp_root).expanduser().resolve()
            log(f"Konfigurasi proyek: {conf_path}")
            log(f"Akar TFTP proyek: {tftp_root}")

            if args.status:
                show_status(tftp_root, conf_path, dnsmasq_bin, is_local_dnsmasq)
                return
            if args.cleanup:
                require_root()
                do_cleanup(tftp_root, conf_path, dnsmasq_bin, is_local_dnsmasq)
                return

            require_root()

            # (1) Saat mulai: hentikan hanya instansi dnsmasq proyek INI.
            # Otoritas DHCP eksternal (ICS/router/NetworkManager) tidak pernah disentuh.
            log("MULAI: menghentikan dnsmasq proyek sebelumnya (DHCP eksternal tidak disentuh)...")
            kill_all_dnsmasq(verbose=True)

            iface, server_ip, network = detect_interface_ip(args.interface)
            if args.server_ip:
                server_ip = args.server_ip
            log(f"Antarmuka: {iface}")
            log(f"IP server: {server_ip}")
            if args.dhcp_authoritative:
                log(f"Jaringan: {network} (pilihan eksplisit: server ini yang memberi lease)")
            else:
                log(f"Jaringan: {network} (DHCP eksternal yang memberi lease; netboot.py hanya mengirim berkas boot ProxyDHCP)")
            log(f"dnsmasq: {dnsmasq_bin} (lokal={is_local_dnsmasq}, konf={conf_path})")

            # Jika biner lokal di direktori skrip ada, JANGAN pasang dnsmasq sistem lewat apt
            if is_local_dnsmasq and not args.no_install:
                log("Biner dnsmasq lokal di direktori skrip ditemukan - pemasangan apt dilewati")
                args.no_install = True
            install_deps(args.no_install)

            prepare_local_tftp_root(tftp_root)

            # Semua aset boot sudah disimpan di dalam proyek; tidak ada unduhan.
            ensure_memdisk(tftp_root)
            ensure_pxelinux_files(tftp_root)
            iso_files = discover_iso_files(tftp_root)

            # logo.bmp di akar proyek adalah sumber latar layar lebar 1366x768 yang
            # dipakai PXELINUX/vesamenu.c32.
            use_logo = install_logo(args.logo, tftp_root, args.no_logo, args.generate_logo)
            _logo_file = tftp_root / "logo.bmp"
            _bmp_w, _bmp_h = read_bmp_dimensions(_logo_file) if _logo_file.exists() else (None, None)
            if _bmp_w and _bmp_h:
                log(f"Ukuran logo.bmp terdeteksi: {_bmp_w}x{_bmp_h} (sumber latar GRUB)")
            eff_w = args.console_width if args.console_width > 0 else DEFAULT_CONSOLE_WIDTH
            eff_h = args.console_height if args.console_height > 0 else DEFAULT_CONSOLE_HEIGHT
            log(f"Framebuffer GRUB: {eff_w}x{eff_h}, margin {GRUB_MENU_MARGINS}")
            wallpaper = prepare_grub_background(tftp_root, use_logo, width=eff_w, height=eff_h)
            write_pxelinux_config(tftp_root, menu_timeout=args.menu_timeout,
                                  menu_default=args.menu_default, use_logo=use_logo,
                                  wallpaper=wallpaper, console_w=eff_w, console_h=eff_h,
                                  iso_files=iso_files)
            write_boot_ipxe(tftp_root, args.kernel_params, menu_timeout=args.menu_timeout, menu_default=args.menu_default, use_logo=use_logo, console_w=eff_w, console_h=eff_h, server_ip=server_ip, wallpaper=wallpaper, iso_files=iso_files)
            # Semua aset PXELINUX berada di akar TFTP, sehingga Etherboot/Patrolbot
            # yang meminta pxelinux.0 di akar memakai menu yang sama dengan klien PXE biasa.

            # Serahkan hanya aset boot yang dikenal kembali ke pemilik proyek setelah penulisan sudo.
            prepare_local_tftp_root(tftp_root)
            copy_boot_assets_to_script_dir(tftp_root)

            write_dnsmasq_conf(conf_path, iface, network, tftp_root, server_ip,
                               authoritative=args.dhcp_authoritative)

            if shutil.which("ufw"):
                print("\n--- Firewall ---")
                run(["ufw", "allow", "67/udp"], check=False)
                run(["ufw", "allow", "69/udp"], check=False)
                run(["ufw", "allow", "4011/udp"], check=False)

            # Info SIAP ditampilkan SEBELUM dnsmasq di latar depan dimulai - setelah ini skrip memblokir.
            print("\n" + "="*70)
            print("SIAP - Netboot PXELINUX bergaya GRUB untuk Debian Bookworm (BIOS lama) - MODE LATAR DEPAN")
            print("="*70)
            print(f"Server: {server_ip} pada {iface}")
            if args.dhcp_authoritative:
                print("DHCP: dnsmasq ini menjadi otoritas lease IP pada tautan ini")
                print(f"dnsmasq: DHCP + PXE + TFTP penuh di {tftp_root}")
            else:
                print("DHCP eksternal: tetap menjadi otoritas IP (ProxyDHCP proyek hanya mengirim data berkas boot)")
                print(f"netboot.py: responder ProxyDHCP pasif dengan menyadap UDP 67 ({iface}) -> {PXELINUX_LOADER} @ {server_ip}")
                print(f"dnsmasq: hanya TFTP di {tftp_root}")
            print(f"dnsmasq: {dnsmasq_bin} (lokal={is_local_dnsmasq}) konf={conf_path}")
            daftar_menu = ["1. Boot ke Harddisk"] + [
                f"{indeks + 2}. Boot ISO {iso.name} lewat RAM"
                for indeks, iso in enumerate(iso_files)
            ]
            jumlah_pilihan = len(daftar_menu)
            rantai_iso = " + ".join(
                f"{ISO_DIR.as_posix()}/{iso.name}" for iso in iso_files
            ) or "(belum ada ISO)"
            bawaan_aktif = "iso1" if args.menu_default == "debian" and iso_files else "local"
            print(f"Rantai berkas boot: {PXELINUX_LOADER} -> vesamenu.c32 + {GRUB_BACKGROUND} -> {MEMDISK_TFTP} + {rantai_iso}")
            print("Aset iPXE tetap ada di proyek tetapi bukan loader menu klien nyata.")
            print("")
            print("Pada KLIEN (mesin BIOS lama, satu LAN):")
            print("  1. BIOS -> Boot -> Aktifkan Network Boot / PXE, BIOS lama (bukan UEFI)")
            print("  2. Urutan boot: Network / PXE paling awal")
            print(f"  3. Boot - Anda akan melihat menu bergaya GRUB dengan {jumlah_pilihan} pilihan:")
            for entri in daftar_menu:
                print(f"       {entri}")
            print(f"     Jika tidak melakukan apa pun selama {args.menu_timeout//1000}s, boot otomatis: {bawaan_aktif}")
            print("     Gunakan tombol panah + Enter untuk memilih")
            print("")
            iso_dir = script_dir() / ISO_DIR
            print(f"Berkas proyek (semuanya di bawah {tftp_root}):")
            print(f"  {script_dir()}/netboot.py                     (skrip ini)")
            print(f"  {DNSMASQ_DIR_ABS}/dnsmasq                     (biner dnsmasq lokal yang tetap disimpan)")
            print(f"  {script_dir()}/pxelinux.0                     (loader menu PXE yang dipakai klien nyata)")
            print(f"  {script_dir()}/pxelinux.cfg/default           (menu {jumlah_pilihan} entri bergaya GRUB)")
            print(f"  {script_dir()}/logo.bmp                       (sumber wallpaper 1366x768 yang dikonversi)")
            print(f"  {script_dir()}/grub-menu.png                  (latar PXELINUX layar lebar 1366x768)")
            print(f"  {script_dir()}/grub-menu-640x480.png          (latar cadangan)")
            print(f"  {script_dir()}/memdisk                        (memuat ISO ke RAM)")
            print(f"  {iso_dir}/                                    ({len(iso_files)} berkas ISO yang ditemukan)")
            for iso in iso_files:
                print(f"    - {iso.name}")
            print(f"  {script_dir()}/undionly.kpxe                  (loader iPXE yang tetap disimpan)")
            print(f"  {script_dir()}/ipxe.pxe                       (loader iPXE alternatif yang tetap disimpan)")
            print(f"  {script_dir()}/boot.ipxe                      (skrip menu iPXE {jumlah_pilihan} entri yang tetap disimpan)")
            print(f"  {DNSMASQ_DIR_ABS}/dnsmasq-ipxe.conf           (konfigurasi yang dibuat)")
            print(f"  {DNSMASQ_DIR_ABS}/dnsmasq.pid / dnsmasq.log / proxy-dhcp.log")
            print("")
            print("Pelacakan masalah di server (di terminal lain):")
            print(f"  tail -f {DNSMASQ_DIR_ABS}/dnsmasq.log {DNSMASQ_DIR_ABS}/proxy-dhcp.log")
            print(f"  cat {DNSMASQ_DIR_ABS}/dnsmasq.pid")
            print("  sudo python3 netboot.py --status")
            print(f"  curl -o /dev/null -v tftp://{server_ip}/{PXELINUX_LOADER}")
            print(f"  curl -o /dev/null -v tftp://{server_ip}/{PXELINUX_CONFIG}")
            print(f"  curl -o /dev/null -v tftp://{server_ip}/{GRUB_BACKGROUND}")
            print(f"  curl -o /dev/null -v tftp://{server_ip}/{MEMDISK_TFTP}")
            for iso in iso_files:
                print(f"  curl -o /dev/null -v tftp://{server_ip}/{ISO_DIR.as_posix()}/{iso.name}")
            print("")
            print("Jika latar GRUB tidak muncul:")
            print(f"  - MENU RESOLUTION di {PXELINUX_CONFIG} harus {eff_w} {eff_h}, sesuai dengan {GRUB_BACKGROUND}")
            print(f"  - Cek: curl -o /dev/null -v tftp://{server_ip}/{GRUB_BACKGROUND}  dan  tail -f {DNSMASQ_DIR_ABS}/dnsmasq.log")
            print("Jika entri ISO gagal:")
            print(f"  - Pastikan {MEMDISK_TFTP} dan berkas ISO di {ISO_DIR.as_posix()}/ dapat dibaca oleh pengguna TFTP")
            print("  - Klien perlu RAM cukup untuk ISO ditambah installer")
            print("="*70)
            print("")

            # BUKAN layanan latar: skrip ini memblokir. Jangan tutup terminal ini.
            # Mulai ProxyDHCP sebelum dnsmasq agar klien dapat boot segera setelah TFTP aktif.
            if not args.dhcp_authoritative:
                responder = start_proxy_dhcp(iface, server_ip, PXELINUX_LOADER)
                if responder.error:
                    err(f"ProxyDHCP tidak dapat dimulai: {responder.error}. "
                        "Jalankan dengan sudo/CAP_NET_RAW agar AF_PACKET tersedia.")
                    stop_proxy_dhcp()
                    return 1
            rc = 0
            try:
                rc = run_dnsmasq_foreground(dnsmasq_bin, conf_path)
            except KeyboardInterrupt:
                print("\n[!] Diinterupsi - menghentikan...", flush=True)
                rc = 130
            except Exception as e:
                err(f"Kegagalan tak terduga: {e}")
                rc = 1
            finally:
                # Sapuan akhir - tidak ada proses proyek yang boleh bertahan setelah berhenti/kegagalan.
                stop_proxy_dhcp()
                kill_all_dnsmasq(verbose=True)
            print("\n" + "="*70)
            print(f"BERHENTI - proses dnsmasq di latar depan keluar dengan kode {rc}. Tidak ada layanan latar proyek yang tersisa.")
            print(f"PID dnsmasq tersisa (otoritas DHCP eksternal memang diharapkan tetap hidup): {get_dnsmasq_pids() or 'tidak ada'}")
            print("="*70)
            return rc

    def _unexpected_interrupt(self) -> int:
        try:
            kill_all_dnsmasq(verbose=True)
        except Exception:
            pass
        return 130


def main() -> int:
    """Titik masuk CLI yang dipertahankan dari skrip eksekutif awal."""
    controller = NetbootController()
    try:
        return controller.run() or 0
    except KeyboardInterrupt:
        return controller._unexpected_interrupt()
