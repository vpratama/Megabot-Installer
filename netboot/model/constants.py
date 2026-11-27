"""Konstanta jalur proyek dan menu boot.

Modul ini sengaja menurunkan PROJECT_DIR dari lokasi paket agar akar TFTP tetap
menjadi direktori proyek setelah kode dipindahkan ke dalam netboot/model/.
"""

from __future__ import annotations

from pathlib import Path

MODEL_DIR = Path(__file__).resolve().parent
PACKAGE_DIR = MODEL_DIR.parent
PROJECT_DIR = PACKAGE_DIR.parent

MEMDISK_NAME = "memdisk"
GRUB_BACKGROUND = "grub-menu.png"
GRUB_BACKGROUND_SMALL = "grub-menu-640x480.png"

# Akar TFTP adalah direktori proyek. Semua aset boot berada langsung di akar;
# PXELINUX menerjemahkan nama tanpa awalan relatif terhadap akar tempat
# pxelinux.0 berada, sedangkan ::path dikirim apa adanya relatif terhadap akar.
ISO_DIR = Path("isos")
DNSMASQ_DIR = Path("dnsmasq")

# Klien BIOS/PXE nyata (termasuk iPXE bawaan VirtualBox) secara andal menjalankan
# SYSLINUX/PXELINUX sebagai program boot berikutnya. Berkas iPXE tetap disimpan
# dan boot.ipxe tetap dibuat, tetapi pxelinux.0 di akar proyek adalah NBP yang disajikan.
PXELINUX_LOADER = "pxelinux.0"
PXELINUX_CONFIG = "pxelinux.cfg/default"
MEMDISK_TFTP = MEMDISK_NAME
PXELINUX_MODULES = (
    "ldlinux.c32",
    "libcom32.c32",
    "libutil.c32",
    "libmenu.c32",
    "menu.c32",
    "vesamenu.c32",
)
SYSLINUX_SEARCH_DIRS = (
    Path("/usr/lib/syslinux/bios"),
    Path("/usr/lib/syslinux"),
    Path("/usr/share/syslinux"),
    Path("/boot"),
)

# Framebuffer yang diminta untuk menu bergaya GRUB. logo.bmp diubah persis
# ke ukuran ini dan latar PNG dibuat dengan geometri yang sama.
DEFAULT_CONSOLE_WIDTH = 1366
DEFAULT_CONSOLE_HEIGHT = 768
# Margin Area teks di dalam wallpaper, bukan koordinat ujung kanan/bawah.
# Nilai lama (768/432) membuat iPXE menyisakan area hitam besar di tepi layar.
GRUB_MENU_MARGINS = (64, 64, 96, 96)         # kiri, kanan, atas, bawah (piksel)
GRUB_MENU_MARGINS_SMALL = (32, 32, 48, 48)   # cadangan konsol 640x480
MEMDISK_CANDIDATES = (
    Path("/usr/lib/syslinux/bios/memdisk"),
    Path("/usr/lib/syslinux/memdisk"),
    Path("/usr/share/syslinux/memdisk"),
    Path("/boot/memdisk"),
)

# Semua yang diperlukan netboot berada di dekat skrip ini. Tidak ada direktori
# TFTP sistem, tidak ada konfigurasi DHCP sistem, dan tidak ada pemasangan
# layanan sistem.
DEFAULT_TFTP_ROOT = PROJECT_DIR
DNSMASQ_DIR_ABS = PROJECT_DIR / DNSMASQ_DIR
DEFAULT_DNSMASQ_CONF = DNSMASQ_DIR_ABS / "dnsmasq-ipxe.conf"
DEFAULT_DNSMASQ_PID = DNSMASQ_DIR_ABS / "dnsmasq.pid"
DEFAULT_DNSMASQ_LOG = DNSMASQ_DIR_ABS / "dnsmasq.log"
PROXY_DHCP_LOG = DNSMASQ_DIR_ABS / "proxy-dhcp.log"
DEFAULT_SERVER_OUTPUT_LOG = DNSMASQ_DIR_ABS / "netboot-server.out"

# Konstanta ProxyDHCP minimal. Balasan sengaja tidak memuat lease, netmask,
# router, atau opsi DNS: server DHCP eksternal tetap menjadi otoritas.
DHCP_MAGIC_COOKIE = b"\x63\x82\x53\x63"
DHCP_DISCOVER, DHCP_OFFER, DHCP_REQUEST, DHCP_ACK, DHCP_INFORM = 1, 2, 3, 5, 11
DHCP_OPTION_PAD, DHCP_OPTION_END = 0, 255
DHCP_OPT_MESSAGE_TYPE = 53
DHCP_OPT_SERVER_IDENTIFIER = 54
DHCP_OPT_VENDOR_CLASS = 60
DHCP_OPT_TFTP_SERVER = 66
DHCP_OPT_BOOTFILE = 67
DHCP_OPT_VENDOR_ENCAP = 43
DHCP_OPT_USER_CLASS = 77
DHCP_OPT_ARCH = 93
DHCP_OPT_PXE_GUID = 97

# Berkas yang benar-benar disajikan melalui TFTP. Daftar ini sengaja eksplisit
# agar chmod/pembersihan tidak menyusuri seluruh proyek (atau .git).
TFTP_ASSETS = (
    "undionly.kpxe",
    "ipxe.pxe",
    "boot.ipxe",
    "logo.bmp",
    GRUB_BACKGROUND,
    GRUB_BACKGROUND_SMALL,
    PXELINUX_LOADER,
    *PXELINUX_MODULES,
    PXELINUX_CONFIG,
    MEMDISK_NAME,
)

__all__ = [name for name in globals() if not name.startswith("_")]
