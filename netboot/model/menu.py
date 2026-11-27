"""Generator menu PXELINUX, skrip iPXE yang tetap disimpan, dan konfigurasi dnsmasq."""

from __future__ import annotations

import ipaddress
from pathlib import Path
from urllib.parse import quote

from .assets import discover_iso_files
from .constants import (
    DEFAULT_CONSOLE_HEIGHT,
    DEFAULT_CONSOLE_WIDTH,
    GRUB_BACKGROUND_SMALL,
    GRUB_MENU_MARGINS,
    GRUB_MENU_MARGINS_SMALL,
    ISO_DIR,
    MEMDISK_TFTP,
    PXELINUX_CONFIG,
)
from .utils import filesystem_user
from ..view.console import log


def _pilih_label_bawaan(menu_default: str, iso_files: list[Path]) -> str:
    """Petakan pilihan CLI ke label entri yang sebenarnya dibuat.

    Opsi ``--menu-default debian`` dipertahankan untuk kompatibilitas dan
    sekarang berarti entri ISO pertama yang ditemukan di folder isos.
    """
    if menu_default == "debian" and iso_files:
        return "iso1"
    return "local"


def _label_iso(nomor: int, nama: str) -> str:
    """Buat teks menu yang ringkas untuk satu berkas ISO."""
    return f"{nomor}. Boot ISO {nama} lewat RAM"


def _tulis_daftar_entri(iso_files: list[Path]) -> str:
    """Daftar entri untuk komentar pada berkas yang dibuat."""
    baris = ["1. Boot ke Harddisk"]
    baris += [
        _label_iso(nomor, iso.name)
        for nomor, iso in enumerate(iso_files, start=2)
    ]
    return "\n".join(f"#   {b}" for b in baris)


def write_pxelinux_config(tftp_root: Path, menu_timeout: int = 10000, menu_default: str = "local",
                          use_logo: bool = True, wallpaper: str | None = None,
                          console_w: int = DEFAULT_CONSOLE_WIDTH,
                          console_h: int = DEFAULT_CONSOLE_HEIGHT,
                          iso_files: list[Path] | None = None):
    """Tulis menu PXELINUX bergaya GRUB dengan ISO yang ditemukan secara dinamis.

    TIMEOUT dalam persepuluh detik di SYSLINUX; CLI tetap memakai milidetik
    demi kompatibilitas dengan menu iPXE. MENU RESOLUTION harus sama dengan
    grub-menu.png atau SYSLINUX membatalkan transfer TFTP dan menampilkan
    latar hitam. Direktori kerja PXELINUX adalah akar proyek, sehingga modul,
    wallpaper, dan memdisk tanpa awalan, sedangkan ISO memakai ::isos/... untuk
    menuju akar TFTP secara eksplisit.
    """
    if iso_files is None:
        iso_files = discover_iso_files(tftp_root)
    timeout_cs = max(0, int(round(menu_timeout / 100.0)))
    default_label = _pilih_label_bawaan(menu_default, iso_files)
    resolution_line = ""
    background_line = ""
    if use_logo and wallpaper:
        resolution_line = f"MENU RESOLUTION {console_w} {console_h}\n"
        # CWD PXELINUX adalah akar proyek, jadi direktif wallpaper cukup
        # memakai nama berkas grub-menu.png.
        background_line = f"MENU BACKGROUND {Path(wallpaper).name}\n"

    blok_entri = []
    local_default = "    MENU DEFAULT\n" if default_label == "local" else ""
    blok_entri.append(f"""LABEL local
    MENU LABEL 1. Boot ke Harddisk
{local_default}    LOCALBOOT 0""")
    for indeks, iso in enumerate(iso_files, start=1):
        nomor = indeks + 1
        label = f"iso{indeks}"
        iso_default = "    MENU DEFAULT\n" if default_label == label else ""
        referensi_iso = f"::{ISO_DIR.as_posix()}/{iso.name}"
        blok_entri.append(f"""LABEL {label}
    MENU LABEL {_label_iso(nomor, iso.name)}
{iso_default}    KERNEL memdisk
    INITRD {referensi_iso}
    APPEND iso raw""")

    daftar_entri = _tulis_daftar_entri(iso_files)
    content = f"""# Dibuat oleh netboot.py - entri ISO ditemukan secara dinamis dari folder isos/.
{daftar_entri}
DEFAULT vesamenu.c32
PROMPT 0
TIMEOUT {timeout_cs}
MENU TITLE GRUB - Menu Boot Debian (PXELINUX)
{resolution_line}{background_line}MENU COLOR border       30;40   #00000000 #00000000 none
MENU COLOR title        1;36;40 #ffffffff #00000000 std
MENU COLOR sel          7;37;40 #40ffffff #a0000000 std
MENU COLOR unsel        37;44   #ffffffff #00000000 std
MENU COLOR hotkey       1;37    #ffffffff #00000000 std
MENU COLOR hotsel       1;7;37;40 #ff000000 #ffffffff all
MENU WIDTH 78
MENU MARGIN 10
MENU ROWS 6
MENU TABMSGROW 14
MENU CMDLINEROW 15
MENU ENDROW 24
MENU TIMEOUTROW 13
MENU VSHIFT 10

{'\n\n'.join(blok_entri)}
"""
    p = tftp_root / PXELINUX_CONFIG
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content)
    jumlah_iso = len(iso_files)
    log(f"Menulis {p} (menu bergaya GRUB: 1 Boot ke Harddisk + {jumlah_iso} entri ISO, bawaan={default_label}, batas waktu={timeout_cs / 10:g}s, latar={wallpaper if use_logo else 'nonaktif'})")
    print(content)
    return p


def write_boot_ipxe(tftp_root: Path, extra_params: str, menu_timeout: int = 10000, menu_default: str = "local",
                    use_logo: bool = True, console_w: int = DEFAULT_CONSOLE_WIDTH,
                    console_h: int = DEFAULT_CONSOLE_HEIGHT, server_ip: str | None = None,
                    wallpaper: str | None = None, iso_files: list[Path] | None = None):
    """Tulis menu iPXE bergaya GRUB yang tetap disimpan sebagai aset proyek.

    Setiap ISO diboot lewat memdisk di akar proyek dengan "iso raw", yang memuat seluruh
    ISO hibrida ke RAM. Tidak ada kernel/initrd Linux terpisah yang dipakai:
    ISO sudah memuat installer sendiri. extra_params tidak diteruskan ke
    MEMDISK karena ISO menyediakan baris perintah installernya sendiri.
    """
    if iso_files is None:
        iso_files = discover_iso_files(tftp_root)
    if extra_params:
        log(f"Catatan: parameter kernel {extra_params!r} tidak dipakai untuk boot ISO MEMDISK")
    default_label = _pilih_label_bawaan(menu_default, iso_files)

    # iPXE tidak punya opsi item --image / menu --x-y-w-h. Tampilan GRUB
    # berasal dari wallpaper dan pasangan warna; jumlah item mengikuti ISO.
    items = ["item --menu grub --key 1 local Boot ke Harddisk"]
    blok_iso = []
    for indeks, iso in enumerate(iso_files, start=1):
        nomor = indeks + 1
        label = f"iso{indeks}"
        teks_menu = _label_iso(nomor, iso.name)
        nama_url = quote(iso.name, safe="")
        items.append(f"item --menu grub --key {nomor} {label} {teks_menu}")
        blok_iso.append(f""":{label}
echo {teks_menu} (MEMDISK)
# "iso raw" diperlukan agar ISO hibrida masuk ke installer bawaan ISO.
echo MEMDISK: tftp://${{next-server}}/{MEMDISK_TFTP} iso raw
echo ISO: tftp://${{next-server}}/{ISO_DIR.as_posix()}/{nama_url}
kernel tftp://${{next-server}}/{MEMDISK_TFTP} iso raw
initrd tftp://${{next-server}}/{ISO_DIR.as_posix()}/{nama_url}
boot || goto failed
exit 0
""")
    menu_block = f"""menu --name grub GRUB - Menu Boot Debian
{'\n'.join(items)}
choose --menu grub --default ${{menu-default}} --timeout ${{menu-timeout}} selected || goto failed
goto ${{selected}}
"""
    colour_block = """colour --basic 7 --rgb 0xffd75f 3 || echo warna sorot tidak didukung
colour --basic 0 --rgb 0x101018 0 || echo warna latar tidak didukung
cpair --foreground 3 --background 0 0 || echo cpair tidak didukung
cpair --foreground 0 --background 3 4 || echo cpair sorot tidak didukung
"""

    # ProxyDHCP kadang tidak mengirim next-server. Kunci agar aset TFTP
    # selalu dimuat dari server ini; kegagalan dhcp tidak boleh menghentikan
    # iPXE yang sudah dikonfigurasi.
    next_server_line = f"set next-server {server_ip}\n" if server_ip else ""
    menu_left, menu_right, menu_top, menu_bottom = GRUB_MENU_MARGINS
    small_left, small_right, small_top, small_bottom = GRUB_MENU_MARGINS_SMALL

    if use_logo and wallpaper:
        picture = f"tftp://${{next-server}}/{wallpaper}"
        small_picture = f"tftp://${{next-server}}/{GRUB_BACKGROUND_SMALL}"
        logo_block = f"""# --- Latar GRUB: {wallpaper} disajikan oleh dnsmasq TFTP ---
# Memerlukan CONSOLE_CMD + CONSOLE_FRAMEBUFFER + IMAGE_PNG pada undionly.kpxe.
# Coba gambar lebar 1366x768 lebih dulu, lalu mode VESA cadangan 640x480.
# Jangan memakai --keep: gambar PNG yang tetap terdaftar mengganggu boot ISO
# berikutnya lewat MEMDISK. Tanpa --keep latar tetap tergambar di framebuffer.
goto show_grub_menu

:show_grub_menu
console --picture {picture} --x {console_w} --y {console_h} --left {menu_left} --right {menu_right} --top {menu_top} --bottom {menu_bottom} || console --picture {small_picture} --x 640 --y 480 --left {small_left} --right {small_right} --top {small_top} --bottom {small_bottom} || goto menu_grub_text
goto menu_grub

"""
    else:
        logo_block = "# --- wallpaper dinonaktifkan atau tidak tersedia - menu teks GRUB ---\ngoto menu_grub\n\n"

    daftar_entri = _tulis_daftar_entri(iso_files)
    blok_iso_text = "\n".join(blok_iso)
    content = f"""#!ipxe
# Netboot Debian Bookworm - BIOS lama lewat iPXE
# Disajikan oleh dnsmasq TFTP sebagai boot.ipxe
# Menu bergaya GRUB dengan {1 + len(iso_files)} pilihan:
{daftar_entri}
dhcp || echo Penyegaran DHCP gagal - memakai pengaturan jaringan yang ada
{next_server_line}set menu-timeout {menu_timeout}
set menu-default {default_label}

{logo_block}:menu_grub
{colour_block}{menu_block}
:menu_grub_text
# Menu teks cadangan dengan pilihan yang sama.
{colour_block}{menu_block}
:local
echo Boot ke Harddisk (sanboot --no-describe --drive 0x80)...
sanboot --no-describe --drive 0x80 || goto local_fallback
exit 0

:local_fallback
echo sanboot gagal - keluar dari iPXE agar BIOS mencoba perangkat boot berikutnya...
exit 1

{blok_iso_text}:failed
echo Boot gagal, masuk ke shell iPXE dalam 5 dtk
sleep 5
shell
goto menu_grub_text
"""
    p = tftp_root / "boot.ipxe"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content)
    log(f"Menulis {p} (menu bergaya GRUB: 1 Boot ke Harddisk + {len(iso_files)} entri ISO, bawaan={default_label}, batas waktu={menu_timeout}ms, wallpaper={wallpaper or 'nonaktif'})")
    print(content)
    return p


def write_dnsmasq_conf(conf_path: Path, iface: str, network: str, tftp_root: Path,
                       server_ip: str, authoritative: bool = False):
    conf_path.parent.mkdir(parents=True, exist_ok=True)
    tftp_user = filesystem_user(tftp_root)

    if authoritative:
        net = ipaddress.ip_network(network, strict=False)
        lease_start = str(net.network_address + 10)
        lease_end = str(net.network_address + 254) if net.num_addresses > 256 else str(net.broadcast_address - 1)
        dhcp_range = f"dhcp-range={lease_start},{lease_end},3600"
        mode_comment = "Katup darurat: dnsmasq ini menjadi otoritas DHCP untuk tautan ini."
        authority_lines = (
            "dhcp-authoritative\n"
            f"dhcp-option=option:router,{server_ip}\n"
            "dhcp-option=option:dns-server,8.8.8.8\n"
        )
    else:
        # Proyek ini sama sekali tidak menjawab DHCP. Responder ProxyDHCP
        # dalam proses di netboot.py hanya mengirim nama berkas boot dan next-server;
        # otoritas DHCP eksternal tetap satu-satunya sumber lease IP.
        dhcp_range = "# DHCP ditangani oleh otoritas eksternal; dnsmasq ini hanya TFTP."
        mode_comment = "Hanya TFTP: ProxyDHCP ditangani oleh netboot.py sendiri."
        authority_lines = ""

    content = f"""# Netboot PXELINUX bergaya GRUB - dibuat oleh netboot.py
# {mode_comment}

# Jangan menjalankan DNS - DNS hulu/jaringan yang menangani.
port=0

# dnsmasq mulai sebagai root, lalu turun ke pemilik akar TFTP proyek ini.
# Dengan tftp-secure, pengguna itu dapat membaca semua berkas boot lokal;
# tidak ada yang ditulis ke direktori TFTP maupun konfigurasi DHCP sistem.
user={tftp_user}

# Hanya dengarkan pada antarmuka LAN yang dipakai netboot.
interface={iface}
bind-interfaces

{dhcp_range}
{authority_lines}
# Klasifikasi PXE ditangani oleh responder ProxyDHCP di netboot.py, termasuk
# klien Etherboot-5.4/Patrolbot-v1 yang tidak mengirim opsi 93. Instansi
# dnsmasq ini sengaja hanya TFTP: tanpa dhcp-range, tanpa opsi DHCP, tanpa
# balasan PXE. Aturan match lama tidak akan membantu: dnsmasq 2.93 tetap
# memerlukan opsi 93 sebelum mengirim opsi boot ProxyDHCP.

# Log ada di dnsmasq/dnsmasq.log (ditetapkan lewat --log-facility pada baris perintah).
log-dhcp
log-queries

# --- TFTP ---
enable-tftp
tftp-root={tftp_root}
tftp-secure

# --- Muatan PXELINUX ---
# Nama berkas boot dan next-server disediakan oleh responder ProxyDHCP di netboot.py.
# Aset iPXE tetap ada di proyek, tetapi klien nyata mendapat PXELINUX:
# VirtualBox mengunduh boot.ipxe sebagai PXE-NBP tanpa menjalankannya dan
# loader kustom kami mengalami triple fault, sedangkan pxelinux.0 berjalan andal.
"""
    conf_path.write_text(content)
    mode = "DHCP penuh (pilihan eksplisit)" if authoritative else "hanya TFTP (ProxyDHCP ada di netboot.py)"
    log(f"Menulis {conf_path} ({mode})")
    print(content)
    return conf_path
