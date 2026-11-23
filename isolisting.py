# Peoplebot-Megabot OS Installer Tools
# PXE Boot ISO Menu Generator - Legacy BIOS, Modern BIOS, UEFI BIOS, and UEFI Secure Boot

import atexit
import fcntl
import ipaddress
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from socketserver import TCPServer
from urllib.parse import quote, unquote, urlsplit

# ── Load .env file ──────────────────────────────────────────────────────────────
def load_dotenv(env_path):
    """Simple .env parser that supports KEY=VALUE and KEY="VALUE" formats."""
    if not os.path.isfile(env_path):
        return
    with open(env_path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            # Skip empty values so hardcoded defaults remain in effect
            if key and value:
                os.environ.setdefault(key, value)


load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

# ── Expand tilde in path ────────────────────────────────────────────────────────
def _expand(p):
    return os.path.expanduser(p) if p.startswith("~") else p


def _env_bool(name, default=False):
    value = os.getenv(name, "").strip().lower()
    return value in ("1", "true", "yes", "on") if value else default


def detect_default_gateway():
    """Return the host's default-router IP, if it can be discovered."""
    try:
        out = subprocess.run(
            ["ip", "route", "show", "default"],
            capture_output=True, text=True, check=False,
        ).stdout
        for line in out.splitlines():
            parts = line.split()
            if parts and parts[0] == "default" and "via" in parts:
                return parts[parts.index("via") + 1]
    except (OSError, IndexError):
        pass
    return ""


def detect_dns_servers():
    """Return up to three non-loopback nameservers from /etc/resolv.conf."""
    try:
        servers = []
        with open("/etc/resolv.conf", encoding="utf-8") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) >= 2 and parts[0] == "nameserver":
                    ip = parts[1]
                    if not ip.startswith("127.") and not ip.startswith("::1"):
                        servers.append(ip)
        if servers:
            return ",".join(servers[:3])
    except OSError:
        pass
    return ""


def corrected_full_dhcp_range():
    """Keep the full-mode DHCP range on the same subnet as PXE_SERVER_IP.

    The host only has an IP on the PXE_SERVER_IP subnet, so a range on a
    different subnet would have no route to the internet. The host octets of
    PXE_DHCP_START/END are preserved; the network portion is corrected.

    Returns (start, end, netmask, was_corrected).
    """
    netmask = "255.255.255.0"
    try:
        net = ipaddress.ip_network(f"{SERVER_IP}/24", strict=False)
        start = ipaddress.ip_address(DHCP_START)
        end = ipaddress.ip_address(DHCP_END)
    except ValueError:
        return DHCP_START, DHCP_END, netmask, False
    if start in net and end in net:
        return str(start), str(end), str(net.netmask), False

    s_host = max(2, min(254, int(start) & 0xFF))
    e_host = max(s_host + 1, min(254, int(end) & 0xFF))
    new_start = str(ipaddress.ip_address(int(net.network_address) + s_host))
    new_end = str(ipaddress.ip_address(int(net.network_address) + e_host))
    return new_start, new_end, str(net.netmask), True


# ── Configuration (read from .env with fallback defaults) ──────────────────────
TFTP_DIR   = os.getenv("TFTP_DIR", os.path.expanduser("~/Downloads/tftp"))
TFTP_DIR   = _expand(TFTP_DIR)
ISO_DIR_NAME = os.getenv("ISO_DIR_NAME", "isos")
EXTRACT_DIR_NAME = os.getenv("EXTRACT_DIR_NAME", "extracted")
ISO_DIR    = os.path.join(TFTP_DIR, ISO_DIR_NAME)
EXTRACT_DIR = os.path.join(TFTP_DIR, EXTRACT_DIR_NAME)
CFG_DIR    = os.path.join(TFTP_DIR, os.getenv("CFG_DIR_NAME", "pxelinux.cfg"))
CFG_FILE   = os.path.join(CFG_DIR,   os.getenv("CFG_FILE_NAME", "default"))

# ── Bundle-root assets served over HTTP ────────────────────────────────────────
# ISOs live at <project>/isos, NOT inside the TFTP root's boot/ folder. The
# post-install guest script and its recovery data also live at the bundle root.
# These are exposed through explicit HTTP routes so no copies or symlinks are
# needed inside boot/.
REPO_ROOT = os.path.dirname(os.path.abspath(__file__))
# The root ISO folder is derived from the same .env values the menu generator
# uses (TFTP_DIR + ISO_DIR_NAME), so there is only one source of truth.
ROOT_ISO_DIR = os.path.realpath(ISO_DIR)


def _bundle_path(env_name, default):
    """Resolve a project-relative asset path configured in .env."""
    return os.path.join(REPO_ROOT, os.getenv(env_name, default).strip())


HTTP_ASSETS = {
    "/setup-peoplebot-guest.sh": (
        _bundle_path("PXE_GUEST_SETUP_SCRIPT", "scripts/setup-peoplebot-guest.sh"),
        "text/x-shellscript; charset=utf-8",
    ),
    "/recovery/payload/guest-payload.tar.gz": (
        _bundle_path("PXE_GUEST_PAYLOAD", "recovery/payload/guest-payload.tar.gz"),
        "application/gzip",
    ),
    "/recovery/manifests/guest-packages.txt": (
        _bundle_path("PXE_GUEST_PACKAGES", "recovery/manifests/guest-packages.txt"),
        "text/plain; charset=utf-8",
    ),
    "/recovery/manifests/guest-enabled-services.txt": (
        _bundle_path("PXE_GUEST_SERVICES", "recovery/manifests/guest-enabled-services.txt"),
        "text/plain; charset=utf-8",
    ),
}

# Variables from .env that are injected into the script served over HTTP so a
# `curl | bash` client gets the exact same configuration as a local run.
GUEST_ENV_KEYS = (
    "GUEST_USER", "GUEST_PASSWORD", "GUEST_HOSTNAME", "GUEST_DOMAIN",
    "GUEST_IFACE", "GUEST_IP", "GUEST_GATEWAY", "GUEST_DNS",
    "GUEST_BASE_URL", "GUEST_ASSET_DIR", "GUEST_PAYLOAD", "GUEST_PACKAGES",
    "GUEST_SKIP_APT", "GUEST_SKIP_NETWORK", "GUEST_START_SERVICES",
    "GUEST_FORCE_ARCH", "GUEST_APT_ADD_REPOS", "GUEST_APT_UPGRADE",
    "GUEST_RESCUEZILLA_REPO", "GUEST_RESCUEZILLA_DEB_URL",
)

# UEFI boot file download URLs (fallback mirrors)
UEFI_URL_IPXE  = os.getenv("UEFI_IPXE_URL",
    "https://mirrors.kernel.org/archlinux/extra/os/x86_64/ipxe-2.0.0-2-x86_64.pkg.tar.zst")
UEFI_URL_SHIM  = os.getenv("UEFI_SHIM_URL",
    "https://mirrors.kernel.org/archlinux/extra/os/x86_64/shim-16.1-1-any.pkg.tar.zst")
UEFI_URL_GRUB  = os.getenv("UEFI_GRUB_URL",
    "http://archive.ubuntu.com/ubuntu/pool/main/g/grub2-signed/grub-efi-amd64-signed_1.215+2.14-2ubuntu1_amd64.deb")
# Legacy BIOS bootloader URL

# Legacy BIOS bootloader URL

INTERFACE   = os.getenv("PXE_INTERFACE", "enp45s0")
SERVER_IP   = os.getenv("PXE_SERVER_IP", "192.168.254.2")
DHCP_START  = os.getenv("PXE_DHCP_START", "192.168.254.100")
DHCP_END    = os.getenv("PXE_DHCP_END", "192.168.254.200")
PXE_DHCP_MODE = os.getenv("PXE_DHCP_MODE", "full").strip().lower()
# Accept common spellings so a typo does not silently start a second DHCP.
PXE_DHCP_MODE_ALIASES = {
    "external": "external", "external_dhcp": "external",
    "dhcp_external": "external", "tftp_only": "external", "tftp": "external",
    "pxe_only": "pxe_only", "proxy": "pxe_only", "proxydhcp": "pxe_only",
    "proxy_dhcp": "pxe_only", "full": "full", "dhcp": "full",
}
PXE_DHCP_MODE = PXE_DHCP_MODE_ALIASES.get(PXE_DHCP_MODE, PXE_DHCP_MODE)
if PXE_DHCP_MODE not in ("full", "pxe_only", "external"):
    raise SystemExit(
        f"Invalid PXE_DHCP_MODE={PXE_DHCP_MODE!r}; "
        "use 'full', 'pxe_only', or 'external'."
    )
PXE_DHCP_LEASE_TIME = os.getenv("PXE_DHCP_LEASE_TIME", "12h")
# Gateway + DNS advertised to clients in full DHCP mode. In pxe_only mode the
# external DHCP server supplies these; the values here are informational.
PXE_DHCP_GATEWAY = os.getenv("PXE_DHCP_GATEWAY", "").strip()
PXE_DHCP_DNS = os.getenv("PXE_DHCP_DNS", "").strip()
INTERNET_SHARING_ENABLE = _env_bool("PXE_INTERNET_SHARING_ENABLE", True)
HTTP_PORT   = int(os.getenv("PXE_HTTP_PORT", "8085"))
MAX_MEMDISK_MB = int(os.getenv("PXE_MAX_MEMDISK_MB", "300"))
# Base URL advertised to fresh guests and injected into the served script.
GUEST_BASE_URL = os.getenv(
    "GUEST_BASE_URL", f"http://{SERVER_IP}:{HTTP_PORT}"
).strip().rstrip("/")

# ── Low-memory live boot settings ──────────────────────────────────────────────
# "nfs"    = mount the extracted live directory over NFS (LOW RAM, recommended)
# "httpfs" = mount filesystem.squashfs in place over HTTP with FUSE (LOW RAM,
#            but requires httpfs/httpfs2 in the client initrd)
# "fetch"  = download the whole squashfs into RAM first (HIGH RAM, fallback)
# "both"   = prefer NFS, but keep the HTTP fetch entry as a compatibility option
LIVE_STREAM_MODE = os.getenv("PXE_LIVE_STREAM_MODE", "nfs").strip().lower()
if LIVE_STREAM_MODE not in ("nfs", "httpfs", "fetch", "both"):
    LIVE_STREAM_MODE = "nfs"
LIVE_OVERLAY_SIZE = os.getenv("PXE_LIVE_OVERLAY_SIZE", "20%").strip()
LIVE_RAMDISK_SIZE = os.getenv("PXE_LIVE_RAMDISK_SIZE", "10%").strip()
BOOT_DEBUG = _env_bool("PXE_BOOT_DEBUG", False)
# Extract only boot files + live media instead of the whole ISO. The active
# megabot ISO is 2.3 GB, but only ~510 MB is needed for PXE; the 1.8 GB
# payload/*.squashfs is never used by live-boot and was the main OOM trigger.
EXTRACT_FULL_ISO = _env_bool("PXE_EXTRACT_FULL_ISO", False)
MAX_EXTRACT_FILE_MB = int(os.getenv("PXE_MAX_EXTRACT_FILE_MB", "700"))

# Host-side streaming: loop-mount each ISO read-only and NFS-export the mount.
# The client then reads only the blocks it needs, so a 2.3 GB ISO never has to
# be copied or buffered in client RAM. "extract" keeps the older selective
# extraction path for hosts without loop-device support (WSL, containers).
ISO_STREAM_MODE = os.getenv("PXE_ISO_STREAM_MODE", "loop_nfs").strip().lower()
if ISO_STREAM_MODE not in ("loop_nfs", "auto", "extract"):
    ISO_STREAM_MODE = "loop_nfs"
ISO_MOUNT_DIR_NAME = os.getenv("PXE_ISO_MOUNT_DIR", "iso-mounted").strip() or "iso-mounted"
ISO_MOUNTS_DIR = os.path.join(TFTP_DIR, ISO_MOUNT_DIR_NAME)
ISO_MOUNTS: dict[str, str] = {}        # safe ISO name -> active loop mount path
ISO_SOURCES: dict[str, str] = {}       # safe ISO name -> served source directory
ISO_SOURCE_MODES: dict[str, str] = {}  # safe ISO name -> "loop_nfs" or "extract"

# Some live squashfs images omit /dev, /run, /sys, /proc and /tmp. The initrd
# cannot hand off to the real root when those directories are missing, so a
# tiny cpio overlay is appended to the served initrd at boot time.
PATCH_INITRD_ENABLE = _env_bool("PXE_PATCH_INITRD_ENABLE", True)
PATCHED_INITRD_DIR_NAME = (
    os.getenv("PXE_PATCHED_INITRD_DIR", "patched").strip() or "patched"
)
PATCHED_INITRD_DIR = os.path.join(TFTP_DIR, PATCHED_INITRD_DIR_NAME)
INITRD_PATCH_CACHE: dict[str, tuple] = {}

GATEWAY_IP = PXE_DHCP_GATEWAY or detect_default_gateway()
DNS_SERVERS = PXE_DHCP_DNS or detect_dns_servers() or GATEWAY_IP

# ── Boot menu: local disk, streaming ISO and ramdisk (memdisk) only ─────────
# Netboot Online, Direct ISO and extracted-ISO menu options have been removed.
# Optional iSCSI media for Clonezilla. Its squashfs is ~309 MB; fetch= stores
# it in a ramfs and a 448 MB guest dies with "System is deadlocked on memory".
# Clonezilla's initrd has iscsistart, so an existing iSCSI target (for example
# iVentoy's iqn.2026-05.com.iventoy:img5) avoids that RAM peak. Leave the target
# empty to fall back to HTTP fetch.
ISCSI_PORTAL = os.getenv("PXE_ISCSI_PORTAL", f"{SERVER_IP},3260").strip()
CLONEZILLA_ISCSI_TARGET = os.getenv("PXE_CLONEZILLA_ISCSI_TARGET", "").strip()
# Standalone low-RAM path for all live ISOs. Debian/Clonezilla initrds contain
# nfsmount + the nfs kernel modules, so mounting the extracted live directory
# over NFS avoids copying a 300-500 MB squashfs into a client ramfs. iVentoy's
# iSCSI target is optional and unavailable whenever this project owns UDP/69.
NFS_MEDIA_ENABLE = _env_bool(
    "PXE_NFS_MEDIA_ENABLE",
    _env_bool("PXE_CLONEZILLA_NFS_ENABLE", True),
)
CLONEZILLA_NFS_ENABLE = NFS_MEDIA_ENABLE  # backwards-compatible alias
NFS_CLIENT_NETWORK = os.getenv("PXE_NFS_CLIENT_NETWORK", "").strip()
# Force NFSv3: a runtime export is not part of an NFSv4 pseudo-root, so an
# NFSv4 mount can fail with "mount point does not exist" even when the directory
# is correctly exported.
# NFSv3 over UDP is used by default: the i686 live initrds shipped by
# Clonezilla do not always include TCP NFS support, and "nfsopts=...,tcp"
# makes live-boot fail with "NFS over TCP not available".
NFS_MEDIA_OPTIONS = os.getenv("PXE_NFS_MEDIA_OPTIONS", "nfsvers=3").strip()
NFS_EXPORTS: dict[str, str] = {}
# ── Bundled dnsmasq (no host install required) ──────────────────────────────────
# Path to the bundled dnsmasq binary (dynamically linked against glibc, which
# every Linux host has). Dynamic linking is required for netlink interface
# enumeration — a static build cannot resolve interface names like "enp45s0".
# Override with DNSMASQ_BIN in .env if you want to use a different binary.
DNSMASQ_BIN = os.getenv("DNSMASQ_BIN", os.path.join(TFTP_DIR, "dnsmasq"))
DNSMASQ_BIN = _expand(DNSMASQ_BIN)
DNSMASQ_SRC_URL = os.getenv(
    "DNSMASQ_SRC_URL", "https://thekelleys.org.uk/dnsmasq/dnsmasq-2.93.tar.xz"
)

# Build dnsmasq arguments based on DHCP mode
# "full"     = dnsmasq is the DHCP server AND provides PXE boot files via TFTP.
#              IP addresses are allocated from PXE_DHCP_START - PXE_DHCP_END
#              with PXE_DHCP_LEASE_TIME.
# "pxe_only" = dnsmasq runs as a proxyDHCP server. It does NOT assign IP
#              addresses and does NOT advertise a gateway/router; the external
#              DHCP server does all of that. dnsmasq only replies to PXE clients
#              with the boot filename and TFTP server address, then serves the
#              boot files over TFTP. This avoids "gateway inaccessible" and
#              "no such file" errors caused by a second DHCP server on the
#              wrong subnet.
# "external" = dnsmasq is TFTP/HTTP ONLY. It never speaks DHCP (not even
#              proxyDHCP). Your existing DHCP server must send option 66
#              (TFTP server = PXE_SERVER_IP) and option 67 (boot filename:
#              "pxelinux.0" for legacy BIOS, "ipxe.efi" for UEFI). Use this
#              when the external DHCP cannot be mixed with proxyDHCP, or when
#              it reports "no filename found" because option 67 is empty.
if PXE_DHCP_MODE == "full":
    DHCP_START_EFF, DHCP_END_EFF, DHCP_NETMASK, DHCP_RANGE_CORRECTED = \
        corrected_full_dhcp_range()
    DHCP_RANGE = (
        f"--dhcp-range={DHCP_START_EFF},{DHCP_END_EFF},"
        f"{DHCP_NETMASK},{PXE_DHCP_LEASE_TIME}"
    )
    DHCP_FILES = True
else:
    DHCP_START_EFF, DHCP_END_EFF = DHCP_START, DHCP_END
    DHCP_NETMASK = "255.255.255.0"
    DHCP_RANGE_CORRECTED = False
    DHCP_FILES = False
    if PXE_DHCP_MODE == "pxe_only":
        # proxyDHCP mode: the proxy range must be on the SAME subnet as the
        # external DHCP server / PXE server IP. Derive it from PXE_SERVER_IP so
        # it always matches the live network (e.g. 192.168.1.110 -> 192.168.1.0).
        try:
            _proxy_net = ipaddress.ip_network(f"{SERVER_IP}/24", strict=False)
            _proxy_net_addr = str(_proxy_net.network_address)
        except ValueError:
            # Fallback if PXE_SERVER_IP is not a valid IPv4 address
            _proxy_net_addr = ".".join(DHCP_START.split(".")[:3]) + ".0"
        DHCP_RANGE = f"--dhcp-range={_proxy_net_addr},proxy"
    else:
        # "external" mode: no DHCP and no proxyDHCP at all.
        DHCP_RANGE = ""

DNSMASQ_ARGS = [
    DNSMASQ_BIN,
    "-d",
    "-i",
    INTERFACE,
    "--bind-interfaces",
]
if DHCP_RANGE:
    DNSMASQ_ARGS.append(DHCP_RANGE)

if PXE_DHCP_MODE == "full":
    # A DHCP lease without a router and DNS leaves the client unable to reach
    # the internet, which makes netboot.xyz fall back to the boot screen.
    if GATEWAY_IP:
        DNSMASQ_ARGS.append(f"--dhcp-option=option:router,{GATEWAY_IP}")
    if DNS_SERVERS:
        DNSMASQ_ARGS.append(f"--dhcp-option=option:dns-server,{DNS_SERVERS}")

# Architecture detection + boot filename (option 67).
# In "full" and "pxe_only" modes dnsmasq supplies the boot filename; UEFI
# clients load ipxe.efi, BIOS loads pxelinux.0. In "external" mode the external
# DHCP server must supply option 66/67 itself (see print_pxe_diagnostics()).
if PXE_DHCP_MODE != "external":
    DNSMASQ_ARGS += [
        "--dhcp-match=set:bios,option:client-arch,0",
        "--dhcp-match=set:efi32,option:client-arch,6",
        "--dhcp-match=set:efi64,option:client-arch,7",
        "--dhcp-match=set:efi64,option:client-arch,9",
        f"--dhcp-boot=tag:bios,pxelinux.0,,{SERVER_IP}",
        f"--dhcp-boot=tag:efi32,ipxe.efi,,{SERVER_IP}",
        f"--dhcp-boot=tag:efi64,ipxe.efi,,{SERVER_IP}",
        f"--dhcp-boot=pxelinux.0,,{SERVER_IP}",
    ]

if PXE_DHCP_MODE == "pxe_only":
    # proxyDHCP mode: per dnsmasq docs, proxyDHCP ALSO needs --pxe-prompt and
    # --pxe-service to advertise boot services to PXE firmware.
    # --dhcp-pxe-vendor accepts "iPXE" vendor class (used by VirtualBox).
    DNSMASQ_ARGS += [
        "--dhcp-pxe-vendor=PXEClient,iPXE",
        "--pxe-prompt=Peoplebot-Megabot PXE Boot,1",
        # basename "pxelinux" -> dnsmasq/PXE appends the ".0" layer suffix
        f"--pxe-service=x86PC,BIOS - pxelinux,pxelinux,{SERVER_IP}",
        # full filenames with a suffix (ipxe.efi) are used as-is
        f"--pxe-service=X86-64_EFI,UEFI - iPXE,ipxe.efi,{SERVER_IP}",
        f"--pxe-service=IA32_EFI,UEFI 32-bit - iPXE,ipxe.efi,{SERVER_IP}",
    ]
DNSMASQ_ARGS += [
    f"--tftp-root={TFTP_DIR}",
    "--enable-tftp",
]
# Always write a PID file (also in proxyDHCP mode) so shutdown can kill the
# real dnsmasq child even when it was launched through pkexec/sudo.
PID_FILE = os.path.join(TFTP_DIR, "dnsmasq.pid")
DNSMASQ_ARGS.append(f"--pid-file={PID_FILE}")
if DHCP_FILES:
    # Keep all state inside the project folder — no writes to /var needed
    DNSMASQ_ARGS.append(f"--dhcp-leasefile={os.path.join(TFTP_DIR, 'dnsmasq.leases')}")
DNSMASQ_ARGS += [
    "--port=0",
]

dnsmasq_proc = None
http_server = None
http_server_error = None
http_thread = None
cleanup_done = False
SERVER_LOCK_FD = None
SERVER_LOCK_DIR = "/tmp/opencode" if os.path.isdir("/tmp/opencode") else "/tmp"
SERVER_LOCK_PATH = os.path.join(SERVER_LOCK_DIR, "pxe-isolisting.lock")
NAT_CHAIN = "PXE_SHARE"
IP_FORWARD_ORIGINAL = None
PRIVILEGE_PREFIX = None


def _detect_privilege_prefix():
    """Find one usable privilege tool and reuse it for every privileged call.

    An explicit SUDO_ASKPASS is preferred because it works in background runs
    where polkit may deny pkexec with "Not authorized". Without one, the desktop
    askpass tools are tried before pkexec.
    """
    global PRIVILEGE_PREFIX

    if PRIVILEGE_PREFIX is not None:
        return PRIVILEGE_PREFIX
    if os.geteuid() == 0:
        PRIVILEGE_PREFIX = []
        return PRIVILEGE_PREFIX

    if shutil.which("sudo"):
        try:
            if subprocess.run(
                ["sudo", "-n", "true"], capture_output=True, check=False, timeout=5
            ).returncode == 0:
                PRIVILEGE_PREFIX = ["sudo", "-n"]
                return PRIVILEGE_PREFIX
        except (OSError, subprocess.SubprocessError):
            pass

    if not os.environ.get("SUDO_ASKPASS"):
        for askpass in ("/usr/bin/ksshaskpass", "/usr/bin/zenity", "/usr/bin/ssh-askpass"):
            if os.path.exists(askpass):
                os.environ["SUDO_ASKPASS"] = askpass
                break

    if shutil.which("sudo") and os.environ.get("SUDO_ASKPASS"):
        try:
            if subprocess.run(
                ["sudo", "-A", "-v"], capture_output=True, check=False, timeout=60
            ).returncode == 0:
                PRIVILEGE_PREFIX = ["sudo", "-A"]
                return PRIVILEGE_PREFIX
        except (OSError, subprocess.SubprocessError):
            pass

    if shutil.which("pkexec"):
        try:
            if subprocess.run(
                ["pkexec", "true"], capture_output=True, check=False, timeout=20
            ).returncode == 0:
                PRIVILEGE_PREFIX = ["pkexec"]
                return PRIVILEGE_PREFIX
        except (OSError, subprocess.SubprocessError):
            pass

    PRIVILEGE_PREFIX = ["sudo", "-A"] if shutil.which("sudo") else []
    return PRIVILEGE_PREFIX


def _privilege_prefix(command):
    """Return the command prefixed with a working privilege-elevation tool."""
    return _detect_privilege_prefix() + list(command)


def _replace_root_owned_dir(path, uid, gid):
    """Replace a root-owned generated directory with a fresh writable one.

    The old tree is deleted permanently (no "root-owned" backup names are
    kept). For the ISO directory the real ISO files are copied back as regular
    files so `isos/` never contains symlinks or leftover backup folders.
    """
    backup = f"{path}.__old_{os.getpid()}"
    counter = 0
    while os.path.lexists(backup):
        counter += 1
        backup = f"{path}.__old_{os.getpid()}-{counter}"

    is_iso_dir = os.path.abspath(path) == os.path.abspath(ISO_DIR)
    iso_names = []
    if is_iso_dir:
        try:
            iso_names = [
                name for name in os.listdir(path)
                if name.lower().endswith(".iso")
            ]
        except OSError:
            iso_names = []

    os.rename(path, backup)
    os.makedirs(path, exist_ok=True)

    if is_iso_dir:
        # Copy real ISO files back; never create symlinks to the old tree.
        for name in iso_names:
            source = os.path.join(backup, name)
            target = os.path.join(path, name)
            if os.path.isfile(source) and not os.path.islink(source):
                try:
                    shutil.copy2(source, target)
                except OSError as exc:
                    print(f"  Warning: could not preserve ISO {name}: {exc}")

    shutil.rmtree(backup, ignore_errors=True)
    print(f"  Replaced root-owned directory: {path}")


def ensure_writable_dirs():
    """Make generated paths writable, without requiring root where possible.

    Earlier runs left root-owned directories behind. When polkit/sudo cannot
    be used, renaming the directory from its writable parent and recreating it
    is enough for generated trees. ISO files are preserved as real files.
    """
    uid, gid = os.getuid(), os.getgid()
    paths = [
        EXTRACT_DIR,
        ISO_MOUNTS_DIR,
        PATCHED_INITRD_DIR,
        CFG_DIR,
        ISO_DIR,
        os.path.join(TFTP_DIR, "tinycore-lists"),
    ]
    for path in paths:
        try:
            os.makedirs(path, exist_ok=True)
        except OSError:
            pass
        try:
            st = os.stat(path)
            needs_fix = (
                st.st_uid != uid
                or not os.access(path, os.W_OK | os.X_OK)
            )
        except OSError:
            continue
        if not needs_fix:
            continue

        print(f"Fixing ownership of generated directory: {path}")
        try:
            _replace_root_owned_dir(path, uid, gid)
            continue
        except OSError as exc:
            print(f"  Directory replacement unavailable ({exc}); trying privilege tool")

        result = subprocess.run(
            _privilege_prefix(["/bin/chown", "-R", f"{uid}:{gid}", path]),
            capture_output=True, text=True, check=False,
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            print(f"  Warning: could not chown {path}: {detail}")

    generated_files = [
        CFG_FILE,
        os.path.join(TFTP_DIR, "uefi_menu.txt"),
    ]
    try:
        generated_files += [
            os.path.join(ISO_DIR, name)
            for name in os.listdir(ISO_DIR)
            if name.lower().endswith(".ipxe")
        ]
    except OSError:
        pass
    for path in generated_files:
        try:
            st = os.stat(path)
        except OSError:
            continue
        if st.st_uid == uid and os.access(path, os.W_OK):
            continue

        # A stale generated file in a writable parent can simply be deleted;
        # the generator recreates it immediately afterwards.
        try:
            os.remove(path)
            print(f"  Removed stale generated file: {path}")
            continue
        except OSError:
            pass

        result = subprocess.run(
            _privilege_prefix(["/bin/chown", f"{uid}:{gid}", path]),
            capture_output=True, text=True, check=False,
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            print(f"  Warning: could not chown {path}: {detail}")


def ensure_repo_ownership():
    """Keep generated files owned by the normal repo user, even under sudo.

    Only entries with a wrong owner are touched. Blindly running `chown -R`
    would update ctime on every ISO every cycle, making the watcher think the
    ISOs were replaced; it would also try to descend into read-only ISO
    mounts. Mount points and everything below them are skipped.
    """
    if os.geteuid() != 0:
        return
    try:
        owner = os.stat(os.path.dirname(os.path.abspath(__file__)))
        uid, gid = owner.st_uid, owner.st_gid
    except OSError:
        return
    if uid == 0 and gid == 0:
        return

    def fix(path):
        try:
            st = os.lstat(path)
        except OSError:
            return
        if st.st_uid == uid and st.st_gid == gid or os.path.ismount(path):
            return
        try:
            os.chown(path, uid, gid, follow_symlinks=False)
        except (OSError, TypeError):
            pass

    for tree in (TFTP_DIR, ISO_DIR):
        if not os.path.isdir(tree):
            continue
        fix(tree)
        for dirpath, dirnames, filenames in os.walk(tree, topdown=True, followlinks=False):
            dirnames[:] = [
                name for name in dirnames
                if not os.path.ismount(os.path.join(dirpath, name))
            ]
            for name in dirnames:
                fix(os.path.join(dirpath, name))
            for name in filenames:
                fix(os.path.join(dirpath, name))


def enable_internet_sharing():
    """Enable IP forwarding + NAT so PXE clients can reach the internet.

    In "full" mode the clients are behind this host and need masquerading.
    In "pxe_only" mode the router already routes clients directly, so the
    rules are harmless (no client traffic is forwarded through this host).
    """
    global IP_FORWARD_ORIGINAL

    if not INTERNET_SHARING_ENABLE:
        print("Internet sharing disabled (PXE_INTERNET_SHARING_ENABLE=false)")
        return

    print(f"Enabling internet connection sharing on {INTERFACE}...")
    if IP_FORWARD_ORIGINAL is None:
        try:
            with open("/proc/sys/net/ipv4/ip_forward", encoding="utf-8") as fh:
                IP_FORWARD_ORIGINAL = fh.read().strip()
        except OSError:
            pass

    # A dedicated iptables chain tags our rules without relying on the
    # xt_comment module, which is unavailable on some nf_tables hosts.
    iface = shlex.quote(INTERFACE)
    chain = shlex.quote(NAT_CHAIN)
    script = f"""
sysctl -w net.ipv4.ip_forward=1 >/dev/null 2>&1 || true
if command -v iptables >/dev/null 2>&1; then
    iptables -t nat -N {chain} 2>/dev/null || true
    iptables -N {chain} 2>/dev/null || true
    iptables -t nat -F {chain} 2>/dev/null || true
    iptables -F {chain} 2>/dev/null || true
    iptables -t nat -C POSTROUTING -j {chain} 2>/dev/null || \\
      iptables -t nat -A POSTROUTING -j {chain}
    iptables -C FORWARD -j {chain} 2>/dev/null || \\
      iptables -A FORWARD -j {chain}
    iptables -t nat -A {chain} -o {iface} -j MASQUERADE
    iptables -A {chain} -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT
    iptables -A {chain} -i {iface} -j ACCEPT
    iptables -A {chain} -o {iface} -j ACCEPT
    echo "iptables NAT/masquerade active on {INTERFACE} via chain {NAT_CHAIN}"
elif command -v nft >/dev/null 2>&1; then
    nft add table inet pxe_share >/dev/null 2>&1 || true
    nft add chain inet pxe_share postrouting '{{ type nat hook postrouting priority srcnat; }}' >/dev/null 2>&1 || true
    nft add chain inet pxe_share forward '{{ type filter hook forward priority filter; }}' >/dev/null 2>&1 || true
    nft flush chain inet pxe_share postrouting >/dev/null 2>&1 || true
    nft flush chain inet pxe_share forward >/dev/null 2>&1 || true
    nft add rule inet pxe_share postrouting oifname {iface} masquerade
    nft add rule inet pxe_share forward iifname {iface} accept
    nft add rule inet pxe_share forward oifname {iface} accept
    echo "nftables NAT/masquerade active on {INTERFACE}"
else
    echo "Warning: neither iptables nor nft found - cannot enable NAT"
fi
"""
    try:
        result = subprocess.run(
            _privilege_prefix(["/bin/sh", "-c", script]),
            capture_output=True, text=True, check=False,
        )
        output = (result.stdout + result.stderr).strip()
        for line in output.splitlines():
            if line.strip():
                print(f"  {line.strip()}")
        if result.returncode != 0:
            print(f"  Warning: internet sharing setup exited with {result.returncode}")
    except Exception as e:
        print(f"  Warning: could not enable internet sharing: {e}")


def disable_internet_sharing():
    """Undo only the NAT rules this script created and restore ip_forward."""
    global IP_FORWARD_ORIGINAL

    chain = shlex.quote(NAT_CHAIN)
    lines = [
        "if command -v iptables >/dev/null 2>&1; then",
        f"    iptables -t nat -D POSTROUTING -j {chain} >/dev/null 2>&1 || true",
        f"    iptables -D FORWARD -j {chain} >/dev/null 2>&1 || true",
        f"    iptables -t nat -F {chain} >/dev/null 2>&1 || true",
        f"    iptables -t nat -X {chain} >/dev/null 2>&1 || true",
        f"    iptables -F {chain} >/dev/null 2>&1 || true",
        f"    iptables -X {chain} >/dev/null 2>&1 || true",
        "fi",
        "if command -v nft >/dev/null 2>&1; then",
        "    nft delete table inet pxe_share >/dev/null 2>&1 || true",
        "fi",
    ]
    if IP_FORWARD_ORIGINAL is not None and IP_FORWARD_ORIGINAL != "1":
        original = shlex.quote(IP_FORWARD_ORIGINAL)
        lines.insert(0, f"sysctl -w net.ipv4.ip_forward={original} >/dev/null 2>&1 || true")

    script = "\n".join(lines) + "\n"
    try:
        subprocess.run(
            _privilege_prefix(["/bin/sh", "-c", script]),
            capture_output=True, text=True, check=False,
        )
    except Exception as exc:
        print(f"  Warning: could not remove internet sharing rules: {exc}")


def stop_existing_dnsmasq():
    """Terminate any dnsmasq process holding DHCP/TFTP ports.

    Uses privilege escalation so root-owned dnsmasq instances can be killed.
    """
    try:
        result = subprocess.run(
            ["pgrep", "-x", "dnsmasq"],
            capture_output=True, text=True, check=False,
        )
        pids = [p for p in result.stdout.split() if p.strip()]
        if not pids:
            return
        print(f"Stopping {len(pids)} stale dnsmasq process(es)...")
        # pkexec/sudo needed because the conflicting processes are usually root-owned
        kill_prefix = _privilege_prefix(["kill", "-9"])
        # kill all in one shot (pass all PIDs)
        subprocess.run(
            kill_prefix + pids,
            capture_output=True, check=False,
        )
        time.sleep(0.8)
        # Verify none remain
        result = subprocess.run(
            ["pgrep", "-x", "dnsmasq"],
            capture_output=True, text=True, check=False,
        )
        survivors = []
        for p in result.stdout.split():
            p = p.strip()
            if not p:
                continue
            # Ignore zombie processes (already dead, just not reaped)
            try:
                with open(f"/proc/{p}/stat", encoding="utf-8") as fh:
                    state = fh.read().split(") ", 1)[1][0]
                if state != "Z":
                    survivors.append(p)
            except (OSError, IndexError):
                survivors.append(p)
        if survivors:
            print(f"  Warning: {len(survivors)} dnsmasq process(es) still running")
    except Exception as e:
        print(f"Warning: could not stop existing dnsmasq: {e}")


def print_pxe_diagnostics():
    """Print the active PXE configuration and check critical boot files."""
    print("\n" + "=" * 70)
    print("PXE SERVER DIAGNOSTICS")
    print("=" * 70)
    print(f"  Mode:              {PXE_DHCP_MODE}")
    print(f"  Interface:         {INTERFACE}")
    print(f"  PXE Server IP:     {SERVER_IP}")
    if PXE_DHCP_MODE == "full":
        print(f"  DHCP IP Range:     {DHCP_START_EFF} - {DHCP_END_EFF}")
        if DHCP_RANGE_CORRECTED:
            print(f"    NOTE: adjusted from configured {DHCP_START}-{DHCP_END} "
                  f"to match PXE_SERVER_IP subnet")
        print(f"  DHCP Lease Time:   {PXE_DHCP_LEASE_TIME}")
        print(f"  Gateway advertised:{GATEWAY_IP or '(none)'}")
        print(f"  DNS advertised:    {DNS_SERVERS or '(none)'}")
    elif PXE_DHCP_MODE == "pxe_only":
        print("  DHCP:              proxyDHCP (IPs/gateway/DNS from external DHCP)")
    else:
        # "external": the router/DHCP server owns addressing AND boot options.
        print("  DHCP:              EXTERNAL (dnsmasq does no DHCP at all)")
        print("  Configure your external DHCP server as follows:")
        print(f"    - Option 66 (TFTP server):   {SERVER_IP}")
        print("    - Option 67 (boot filename): pxelinux.0  [legacy BIOS]")
        print("                                 ipxe.efi     [UEFI]")
        print("    If the DHCP UI has separate fields, fill the legacy/BIOS")
        print("    filename field with 'pxelinux.0'. Leaving it empty produces")
        print("    'no filename found' / 'PXE-E53: No boot filename received'.")
        print("    If it only accepts ONE filename, use pxelinux.0 for BIOS or")
        print("    ipxe.efi for UEFI; switch PXE_DHCP_MODE='pxe_only' if you need")
        print("    dnsmasq to advertise both automatically.")
    sharing_state = "ENABLED" if INTERNET_SHARING_ENABLE else "disabled"
    print(f"  Internet sharing:  {sharing_state} (NAT on {INTERFACE})")
    print(f"  TFTP Root:         {TFTP_DIR}")
    print(f"  HTTP Port:         {HTTP_PORT}")
    stream_mode = {
        "loop_nfs": "LOOP MOUNT + NFS (no copy)",
        "auto": "LOOP MOUNT + NFS, fallback extract",
        "extract": "SELECTIVE extraction",
    }.get(ISO_STREAM_MODE, ISO_STREAM_MODE)
    print(f"  ISO source:        {stream_mode}")
    print(f"  ISO mount dir:     {ISO_MOUNTS_DIR}")
    extract_mode = "FULL ISO" if EXTRACT_FULL_ISO else "SELECTIVE boot files"
    print(f"  ISO extraction:    {extract_mode} (fallback only)")
    print(f"  Initrd root fix:   "
          f"{'ENABLED' if PATCH_INITRD_ENABLE else 'disabled'} "
          f"({PATCHED_INITRD_DIR})")
    print(f"  Live media mode:   {LIVE_STREAM_MODE} "
          f"(overlay={LIVE_OVERLAY_SIZE}, ramdisk={LIVE_RAMDISK_SIZE})")
    print(f"  NFS live media:    {'ENABLED' if NFS_MEDIA_ENABLE else 'disabled'}")
    print(f"  Boot files check:")
    for fname in ("pxelinux.0", "menu.c32", "ldlinux.c32", "ipxe.efi",
                  "memdisk"):
        fpath = os.path.join(TFTP_DIR, fname)
        status = "OK" if (os.path.isfile(fpath) and os.path.getsize(fpath) > 1024) else "MISSING"
        print(f"    [{status:>7}] {fname}")
    print("  NOTE for VirtualBox:")
    print("    - Network adapter MUST be 'Bridged Adapter' (not NAT), bridged to:")
    print(f"      {INTERFACE}")
    print("    - NAT mode blocks PXE broadcasts and makes the gateway unreachable.")
    print("=" * 70 + "\n")


def start_dnsmasq_with_gui_auth():
    """Start the bundled dnsmasq via pkexec/sudo, prompting for admin rights."""
    global dnsmasq_proc, DNSMASQ_ARGS

    # Make sure clients have a path to the internet before they boot.
    enable_internet_sharing()

    # Ensure the bundled binary exists (build it if needed)
    ensure_dnsmasq()
    DNSMASQ_ARGS[0] = DNSMASQ_BIN  # refresh in case ensure_dnsmasq changed it

    # Free DHCP/TFTP ports from any system dnsmasq. In "external" mode the
    # external DHCP server may itself be dnsmasq; killing it would take down
    # addressing for the whole network, so leave other dnsmasq processes alone.
    if PXE_DHCP_MODE == "external":
        print("External DHCP mode: leaving existing dnsmasq processes untouched.")
    else:
        stop_existing_dnsmasq()

    cmd = _privilege_prefix(DNSMASQ_ARGS)

    print_pxe_diagnostics()
    print(f"Starting dnsmasq: {DNSMASQ_BIN}")
    print("Requesting administrator privileges...")
    # Own process group: shutdown can signal the launcher and dnsmasq child
    # together with one privileged kill, even when started through pkexec.
    dnsmasq_proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    )
    time.sleep(2)

    if dnsmasq_proc.poll() is not None:
        output = dnsmasq_proc.stdout.read().strip()
        print("Failed to start dnsmasq (authentication canceled or port conflict).")
        if output:
            print(f"  dnsmasq: {output}")
        sys.exit(1)


def _proc_cmdline(pid):
    """Return /proc/<pid>/cmdline as a space-separated string."""
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as fh:
            data = fh.read()
        return data.replace(b"\0", b" ").decode("utf-8", "replace")
    except (OSError, ValueError):
        return ""


def _pid_alive(pid):
    """True when the PID exists and is not a zombie."""
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as fh:
            state = fh.read().split(") ", 1)[1][0]
        return state != "Z"
    except (OSError, IndexError):
        return False


def _pid_file_pid():
    """Read the PID dnsmasq wrote, if available."""
    try:
        with open(PID_FILE, encoding="utf-8") as fh:
            return int(fh.read().strip())
    except (OSError, ValueError):
        return None


def _is_our_launcher(pid):
    """Identify the pkexec/sudo wrapper we started dnsmasq through."""
    cmd = _proc_cmdline(pid)
    return bool(cmd) and DNSMASQ_BIN in cmd and (
        "pkexec" in cmd or "sudo" in cmd or "dnsmasq" in cmd
    )


def _is_our_dnsmasq(pid):
    """Avoid killing an unrelated dnsmasq if the PID file was recycled."""
    cmd = _proc_cmdline(pid)
    return bool(cmd) and (
        DNSMASQ_BIN in cmd or (TFTP_DIR in cmd and "dnsmasq" in cmd)
    )


def _kill_targets(targets, sig="TERM"):
    """Signal PIDs or negative process-group IDs with privilege escalation."""
    targets = [str(target) for target in targets if str(target)]
    if not targets:
        return
    try:
        subprocess.run(
            _privilege_prefix(["kill", f"-{sig}", "--"] + targets),
            capture_output=True, text=True, check=False, timeout=10,
        )
    except Exception as exc:
        print(f"  Warning: could not send {sig} to {targets}: {exc}")


def find_isolisting_pids():
    """Return PIDs of other Python processes running this same launcher."""
    me = os.getpid()
    script_name = os.path.basename(__file__)
    script_path = os.path.abspath(__file__)
    found = []
    try:
        entries = os.listdir("/proc")
    except OSError:
        return found
    for entry in entries:
        if not entry.isdigit():
            continue
        pid = int(entry)
        if pid == me:
            continue
        cmd = _proc_cmdline(pid)
        if not cmd:
            continue
        tokens = cmd.split()
        # Only a process actually executed as Python counts. A parent shell
        # whose command line merely mentions isolisting.py must not be killed.
        if not tokens or not os.path.basename(tokens[0]).lower().startswith("python"):
            continue
        if any(script_path in tok or script_name in tok for tok in tokens[1:]):
            found.append(pid)
    return found


def kill_existing_isolisting_instances():
    """Stop any previous isolisting.py launcher so only one server can run.

    TERM lets the old instance run its own graceful cleanup (ports, NFS,
    mounts). KILL is used only for a launcher that ignores TERM.
    """
    pids = find_isolisting_pids()
    if not pids:
        return
    print(f"Stopping {len(pids)} existing isolisting.py process(es): {pids}")
    _kill_targets(pids, "TERM")
    deadline = time.time() + 5
    while time.time() < deadline and any(_pid_alive(pid) for pid in pids):
        time.sleep(0.1)
    survivors = [pid for pid in pids if _pid_alive(pid)]
    if survivors:
        print(f"  Forcing stale launcher(s) to stop: {survivors}")
        _kill_targets(survivors, "KILL")
        time.sleep(0.5)


def kill_http_port_processes():
    """Kill any process still listening on the HTTP port."""
    pids = []
    for cmd in (
        ["fuser", f"{HTTP_PORT}/tcp"],
        ["lsof", "-i", f":{HTTP_PORT}", "-t"],
    ):
        try:
            result = subprocess.run(
                cmd, capture_output=True, text=True, check=False, timeout=10,
            )
            pids = [p for p in result.stdout.strip().split() if p.isdigit()]
            if pids:
                break
        except (OSError, subprocess.SubprocessError):
            continue
    if not pids:
        return
    print(f"Stopping process(es) on HTTP port {HTTP_PORT}: {pids}")
    for pid in pids:
        _kill_targets([pid], "KILL")
    time.sleep(0.5)


def kill_stale_service_processes():
    """Sweep up every PXE service process left by any earlier run."""
    stop_existing_dnsmasq()
    kill_http_port_processes()


def stop_dnsmasq():
    """Stop the dnsmasq instance this script started (and its launcher)."""
    global dnsmasq_proc

    targets, watched = set(), set()
    launcher_pid = dnsmasq_proc.pid if dnsmasq_proc is not None else None

    if launcher_pid and _pid_alive(launcher_pid) and _is_our_launcher(launcher_pid):
        targets.add(f"-{launcher_pid}")
        watched.add(launcher_pid)

    pid_from_file = _pid_file_pid()
    if pid_from_file and _is_our_dnsmasq(pid_from_file):
        targets.add(str(pid_from_file))
        watched.add(pid_from_file)

    if not targets:
        # Fallback: only match our bundled binary path, never a system dnsmasq.
        try:
            result = subprocess.run(
                ["pgrep", "-f", re.escape(DNSMASQ_BIN)],
                capture_output=True, text=True, check=False,
            )
            for text in result.stdout.split():
                pid = int(text)
                if _is_our_dnsmasq(pid):
                    targets.add(str(pid))
                    watched.add(pid)
        except (OSError, ValueError):
            pass

    if not targets:
        return

    print("Stopping dnsmasq...")
    _kill_targets(targets, "TERM")

    deadline = time.time() + 5
    while time.time() < deadline and any(_pid_alive(pid) for pid in watched):
        time.sleep(0.1)

    survivors = [pid for pid in watched if _pid_alive(pid)]
    if survivors:
        print("  Forcing dnsmasq to stop...")
        force_targets = set()
        for pid in survivors:
            force_targets.add(str(pid))
            if pid == launcher_pid:
                force_targets.add(f"-{pid}")
        _kill_targets(force_targets, "KILL")
        time.sleep(0.5)

    if dnsmasq_proc is not None:
        try:
            dnsmasq_proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
        except Exception:
            pass
        dnsmasq_proc = None

    try:
        os.remove(PID_FILE)
    except OSError:
        pass


def stop_http_server():
    """Shut down the in-process HTTP server and release its port."""
    global http_server

    server = http_server
    if server is None:
        return
    print("Stopping HTTP server...")
    try:
        server.shutdown()
    except Exception:
        pass
    try:
        server.server_close()
    except Exception:
        pass
    http_server = None


def _handle_exit_signal(signum, frame=None):
    """Convert termination signals into an orderly full cleanup."""
    try:
        name = signal.Signals(signum).name
    except (ValueError, AttributeError):
        name = str(signum)
    print(f"\nReceived {name}; shutting down all services...")
    cleanup()
    sys.exit(0)


def _excepthook(exc_type, exc_value, exc_tb):
    """Last-resort cleanup for unhandled crashes outside the main wrapper."""
    traceback.print_exception(exc_type, exc_value, exc_tb)
    cleanup()


def cleanup(signum=None, frame=None):
    """Stop every service started by this script. Safe to call repeatedly."""
    global cleanup_done

    if cleanup_done:
        return
    cleanup_done = True
    print("\nShutting down PXE server and all started services...")

    steps = (
        ("HTTP server", stop_http_server),
        ("NFS exports", remove_nfs_exports),
        ("dnsmasq", stop_dnsmasq),
        ("ISO stream mounts", unmount_all_iso_streams),
        ("NAT rules", disable_internet_sharing),
        # Final sweep: kill any dnsmasq/HTTP process still left from any run,
        # including ones this instance did not start.
        ("stale service processes", kill_stale_service_processes),
    )
    for label, func in steps:
        try:
            func()
        except Exception as exc:
            print(f"  Warning: could not stop {label}: {exc}")
    print("Cleanup complete.")


def download_file(url, dest, member=None):
    """Download a file from URL to destination.

    If `member` is set and the URL points to a .tar.zst / .tar.gz / .tar.xz
    or .deb package, extract that member into `dest` instead of saving the
    raw download.
    """
    print(f"Downloading {os.path.basename(dest)} from {url}...")
    is_archive = url.endswith((".tar.zst", ".tar.xz", ".tar.gz", ".tgz", ".deb"))
    tmp = dest + ".download"
    try:
        req = urllib.request.Request(
            url, headers={"User-Agent": "Mozilla/5.0 (PXE-Installer-Tools)"}
        )
        with urllib.request.urlopen(req, timeout=120) as response, \
             open(tmp, "wb") as out:
            shutil.copyfileobj(response, out)
        if is_archive and member:
            if url.endswith(".deb"):
                # .deb is an ar archive containing data.tar.{xz,zst,gz}
                ar_list = subprocess.run(
                    ["ar", "t", tmp], capture_output=True, text=True, check=True
                ).stdout.split()
                data_members = [m for m in ar_list if m.startswith("data.tar.")]
                if not data_members:
                    raise FileNotFoundError("data.tar.* inside .deb")
                data_member = data_members[0]
                tmpdir = dest + ".extract"
                shutil.rmtree(tmpdir, ignore_errors=True)
                os.makedirs(tmpdir, exist_ok=True)
                try:
                    data_tar = os.path.join(tmpdir, data_member)
                    with open(data_tar, "wb") as fh:
                        subprocess.run(
                            ["ar", "p", tmp, data_member], stdout=fh, check=True
                        )
                    subprocess.run(
                        ["tar", "-xf", data_tar, "-C", tmpdir, member], check=True
                    )
                    extracted = os.path.join(tmpdir, member.lstrip("./"))
                    shutil.copy2(extracted, dest)
                finally:
                    shutil.rmtree(tmpdir, ignore_errors=True)
                    os.remove(tmp)
            else:
                import tarfile
                tmpdir = dest + ".extract"
                shutil.rmtree(tmpdir, ignore_errors=True)
                os.makedirs(tmpdir, exist_ok=True)
                try:
                    with tarfile.open(tmp, "r:*") as tf:
                        matches = [m for m in tf.getmembers()
                                   if m.isfile() and m.name.endswith("/" + member)]
                        if not matches:
                            raise FileNotFoundError(member)
                        tf.extract(matches[0], tmpdir)
                    extracted = os.path.join(tmpdir, matches[0].name)
                    shutil.copy2(extracted, dest)
                    shutil.rmtree(tmpdir, ignore_errors=True)
                    os.remove(tmp)
                except Exception:
                    shutil.rmtree(tmpdir, ignore_errors=True)
                    raise
        else:
            shutil.move(tmp, dest)

        size = os.path.getsize(dest)
        if size > 1024:
            print(f"  ✓ Downloaded ({size:,} bytes)")
            return True
        else:
            print(f"  ✗ File too small ({size} bytes), likely corrupted")
            os.remove(dest)
            return False
    except Exception as e:
        print(f"  ✗ Failed: {e}")
        if os.path.exists(tmp):
            os.remove(tmp)
        return False


def ensure_dnsmasq():
    """Build the bundled dnsmasq from source if it is not present.

    Returns the path to a usable dnsmasq binary. Falls back to a host-installed
    dnsmasq if the build fails (missing compiler or no internet).
    """
    global DNSMASQ_BIN

    if os.path.isfile(DNSMASQ_BIN) and os.access(DNSMASQ_BIN, os.X_OK):
        return DNSMASQ_BIN

    print(f"Bundled dnsmasq not found at {DNSMASQ_BIN}")
    host_dnsmasq = shutil.which("dnsmasq")
    if not all([shutil.which("gcc"), shutil.which("make"), shutil.which("tar")]):
        if host_dnsmasq:
            print(f"  Build tools missing — falling back to host dnsmasq: {host_dnsmasq}")
            DNSMASQ_BIN = host_dnsmasq
            return DNSMASQ_BIN
        print("  ✗ Cannot build dnsmasq: gcc/make/tar not available.")
        return DNSMASQ_BIN

    print("  Building bundled dnsmasq from source (dynamic link for netlink support)...")
    tmpdir = os.path.join(TFTP_DIR, ".dnsmasq-build")
    try:
        shutil.rmtree(tmpdir, ignore_errors=True)
        os.makedirs(tmpdir, exist_ok=True)
        archive = os.path.join(tmpdir, "dnsmasq.tar.xz")
        if not download_file(DNSMASQ_SRC_URL, archive):
            raise RuntimeError("source download failed")

        subprocess.run(["tar", "-xf", archive, "-C", tmpdir], check=True)
        srcdirs = [d for d in os.listdir(tmpdir) if d.startswith("dnsmasq-")]
        if not srcdirs:
            raise RuntimeError("source archive has no dnsmasq directory")
        srcdir = os.path.join(tmpdir, srcdirs[0])

        # Dynamic build (needs only glibc, present on all Linux hosts).
        # A static build cannot enumerate interfaces via netlink.
        env = os.environ.copy()
        subprocess.run(
            ["make", "-j4", "CFLAGS=-Wall -O2"],
            cwd=srcdir, env=env, check=True,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        built = os.path.join(srcdir, "src", "dnsmasq")
        if not os.path.isfile(built):
            raise RuntimeError("build produced no binary")
        shutil.copy2(built, DNSMASQ_BIN)
        os.chmod(DNSMASQ_BIN, 0o755)
        print(f"  ✓ Built dnsmasq: {DNSMASQ_BIN}")
    except Exception as e:
        print(f"  ✗ Build failed: {e}")
        if host_dnsmasq:
            print(f"  Falling back to host dnsmasq: {host_dnsmasq}")
            DNSMASQ_BIN = host_dnsmasq
        else:
            print("  ✗ No usable dnsmasq available. DHCP/TFTP will not start.")
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    return DNSMASQ_BIN


def ensure_boot_files():
    """Ensure all necessary PXE boot files are present, downloading if needed."""
    print(f"Boot directory: {TFTP_DIR}")

    # ── Legacy BIOS files ────────────────────────────────────────────────────
    legacy_files = ["pxelinux.0", "ldlinux.c32", "libutil.c32", "menu.c32", "memdisk"]
    legacy_missing = []
    for fname in legacy_files:
        path = os.path.join(TFTP_DIR, fname)
        if os.path.isfile(path) and os.path.getsize(path) > 1024:
            sz = os.path.getsize(path)
            print(f"  ✓ {fname} ({sz:,} bytes)")
        else:
            legacy_missing.append(fname)
            print(f"  ✗ {fname} NOT FOUND or invalid")

    if legacy_missing:
        print(f"\nMissing legacy BIOS files: {', '.join(legacy_missing)}")
        # Try to copy pxelinux.0 from system syslinux
        system_px = "/usr/lib/syslinux/bios/pxelinux.0"
        if os.path.isfile(system_px) and os.path.getsize(system_px) > 1024:
            import shutil
            shutil.copy2(system_px, os.path.join(TFTP_DIR, "pxelinux.0"))
            print(f"  ↓ Copied pxelinux.0 from system syslinux")
        else:
            print("Install from your distribution's package:")
            print("  Debian/Ubuntu: sudo apt install syslinux-common")
            print("  Fedora/RHEL:   sudo dnf install syslinux")
            print("  Arch:          sudo pacman -S syslinux")

    # ── iPXE / UEFI files (self-contained, working sources) ──────────────────
    # Direct URLs where available; Arch packages otherwise (with member path).
    # Format: filename -> (url, member_inside_archive or None)
    efi_map = {
        "undionly.kpxe": ("https://boot.ipxe.org/undionly.kpxe", None),
        "ipxe.pxe":      ("https://boot.ipxe.org/ipxe.pxe", None),
        "ipxe.efi":      (UEFI_URL_IPXE, "ipxe/x86_64/ipxe.efi"),
        "shimx64.efi":   (UEFI_URL_SHIM, "shim/shimx64.efi"),
        "mmx64.efi":     (UEFI_URL_SHIM, "shim/mmx64.efi"),
        "grubx64.efi":   (UEFI_URL_GRUB,
                          "./usr/lib/grub/x86_64-efi-signed/grubx64.efi.signed"),
    }
    for fname, (url, member) in efi_map.items():
        path = os.path.join(TFTP_DIR, fname)
        if os.path.isfile(path) and os.path.getsize(path) > 1024:
            sz = os.path.getsize(path)
            print(f"  ✓ {fname} ({sz:,} bytes)")
        else:
            if os.path.exists(path):
                os.remove(path)
            print(f"  ↓ {fname} missing/invalid — downloading...")
            download_file(url, path, member=member)



def safe_extract_name(iso_name):
    """Return the directory name used for an ISO's extracted content."""
    return os.path.splitext(iso_name)[0].replace(" ", "_")


def get_iso_signatures():
    """Map each ISO filename to a fingerprint so we detect replaced ISOs.

    Uses size, mtime, ctime (inode change time) and inode number so a file
    replaced with a new one is detected even if its timestamp was preserved.
    """
    sigs = {}
    try:
        for name in sorted(os.listdir(ISO_DIR)):
            if name.lower().endswith(".iso"):
                p = os.path.join(ISO_DIR, name)
                st = os.stat(p)
                sigs[name] = (st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino)
    except OSError:
        pass
    return sigs


def repo_owner():
    """Return the uid/gid of the repository root (the normal repo user)."""
    try:
        st = os.stat(REPO_ROOT)
        return st.st_uid, st.st_gid
    except OSError:
        return os.getuid(), os.getgid()


def normalize_iso_files():
    """Keep `isos/` as real, regular files owned by the repo user.

    Other installer copies on this machine sometimes drop symlinks that point
    into root-owned backup folders. Those must never be served as ISOs: a
    dangling link breaks the menu and a live link breaks ownership rules. Every
    symlink is resolved and replaced with a real copy, and `.gitkeep` is
    recreated when missing.
    """
    uid, gid = repo_owner()
    try:
        names = sorted(os.listdir(ISO_DIR))
    except OSError:
        return
    for name in names:
        if not name.lower().endswith(".iso"):
            continue
        path = os.path.join(ISO_DIR, name)
        if os.path.islink(path):
            target = os.path.realpath(path)
            tmp = f"{path}.real_{os.getpid()}"
            print(f"  Replacing symlinked ISO with a real file: {name} -> {target}")
            try:
                if os.path.isfile(target):
                    shutil.copyfile(target, tmp)
                    os.chmod(tmp, 0o644)
                    try:
                        os.chown(tmp, uid, gid)
                    except OSError:
                        pass
                    os.replace(tmp, path)
                else:
                    print(f"  Removing broken ISO symlink: {name}")
                    os.unlink(path)
            except OSError as exc:
                print(f"  Warning: could not replace ISO symlink {name}: {exc}")
                if os.path.lexists(tmp):
                    os.unlink(tmp)
        elif os.path.isfile(path):
            try:
                st = os.stat(path)
                if st.st_uid != uid or st.st_gid != gid:
                    try:
                        os.chown(path, uid, gid)
                    except OSError:
                        pass
                if stat.S_IMODE(st.st_mode) != 0o644:
                    os.chmod(path, 0o644)
            except OSError:
                pass

    keep = os.path.join(ISO_DIR, ".gitkeep")
    if not os.path.lexists(keep):
        with open(keep, "a", encoding="utf-8"):
            pass
        try:
            os.chown(keep, uid, gid)
        except OSError:
            pass
        os.chmod(keep, 0o644)


# Paths that contain everything a live/installer netboot actually needs.
# Anything outside these trees is dead weight for PXE (package pools, extra
# payload images, EFI-only payloads, documentation, etc.).
BOOT_PATH_PREFIXES = (
    "live/", "casper/", "install.amd/", "install.386/", "install/",
    "boot/", "isolinux/", "syslinux/", "pxe/", "netboot/",
    "cde/", "tce/",
)
# Never extract these: the active megabot ISO keeps a 1.8 GB unused squashfs
# under payload/, and Debian/Ubuntu pools can be multiple gigabytes.
EXCLUDED_PATH_PREFIXES = (
    "payload/", "pool/", "dists/", "efi/", "doc/", "firmware/",
    ".disk/", "isolinux/boot.cat",
)
BOOT_FILE_NAMES = (
    "vmlinuz", "linux", "initrd", "initramfs", "core.gz",
    "filesystem.squashfs", "onboot.lst", "onboot64.lst",
)


def _force_remove_path(path):
    """Remove a generated path, escalating only if normal removal fails."""
    if not os.path.lexists(path):
        return True
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path, ignore_errors=True)
    else:
        try:
            os.remove(path)
        except OSError:
            pass
    if os.path.lexists(path):
        result = subprocess.run(
            _privilege_prefix(["rm", "-rf", "--", path]),
            capture_output=True, text=True, check=False,
        )
        if result.returncode != 0:
            print(f"  Warning: could not remove {path}")
            return False
    return not os.path.lexists(path)


def _unescape_proc_path(value):
    """Decode the octal escapes used by /proc/mounts."""
    return re.sub(
        r"\\([0-7]{3})", lambda match: chr(int(match.group(1), 8)), value
    )


def _mounted_targets():
    """Return real paths of all currently mounted filesystems."""
    targets = set()
    try:
        with open("/proc/mounts", encoding="utf-8") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) >= 2:
                    targets.add(os.path.realpath(_unescape_proc_path(parts[1])))
    except OSError:
        pass
    return targets


def _is_mounted(path):
    return os.path.realpath(path) in _mounted_targets()


def stream_mount_dir(safe_name):
    """Directory where an ISO is loop-mounted for direct host-side streaming."""
    return os.path.join(ISO_MOUNTS_DIR, safe_name)


def iso_source_dir(safe_name):
    """Return the directory that currently serves this ISO's files."""
    return ISO_SOURCES.get(safe_name) or os.path.join(EXTRACT_DIR, safe_name)


def iso_source_rel(safe_name):
    """Return the source directory relative to the TFTP/HTTP root."""
    return os.path.relpath(iso_source_dir(safe_name), TFTP_DIR)


LIVE_ROOT_DIRS_SCRIPT = """#!/bin/sh
# Prepended by isolisting.py to init-bottom/ORDER: create virtual filesystem
# mount points that are missing from some live squashfs images before udev and
# init try to move /dev, /run, /sys and /proc into the real root.
for d in dev run sys proc tmp; do
    mkdir -p "${rootmnt}/$d" 2>/dev/null || true
done
[ -d "${rootmnt}/tmp" ] && chmod 1777 "${rootmnt}/tmp" 2>/dev/null || true

# Report detected keyboards/mice so PS/2 and USB input can be verified after
# a PXE live boot without logging into the guest.
if [ -r /proc/bus/input/devices ]; then
    echo "=== INPUT DEVICES ===" > /dev/ttyS0 2>/dev/null || true
    cat /proc/bus/input/devices > /dev/ttyS0 2>/dev/null || true
fi
exit 0
"""

ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
# Live initrds are not always zstd-compressed: Clonezilla i686 uses XZ and
# Debian's netinst initrd is gzip. Detect every common format by magic bytes.
INITRD_COMPRESSION = (
    (ZSTD_MAGIC, ("zstd", "-dc")),
    (b"\x1f\x8b", ("gzip", "-dc")),
    (b"\xfd7zXZ\x00", ("xz", "-dc")),
    (b"BZh", ("bzip2", "-dc")),
)
INITRD_BOTTOM_HOOK = "/scripts/init-bottom/zz-create-root-dirs \"$@\"\n"
INPUT_MODULES = (
    # PS/2 keyboard and mouse (i8042/atkbd are built into this kernel).
    "psmouse",
    # USB keyboard, mouse and VirtualBox USB tablet.
    "usbcore", "ehci_hcd", "xhci_hcd", "usbhid", "hid_generic",
)
# Preload the NIC drivers used by the common virtual/physical PXE clients.
# Without a driver the live initramfs cannot run DHCP even though the PXE ROM
# already got a lease, which shows up as "eth0: no IPv4 address".
# Guests are real PCs (not just VirtualBox), so cover the wired NIC families
# commonly found on desktops, laptops and servers. All names below exist in the
# Clonezilla i686 initrd; modprobe simply ignores absent ones.
NETWORK_MODULES = (
    # Intel
    "e100", "e1000", "e1000e", "igb", "igbvf", "igc", "ixgbe", "ixgbevf",
    "i40e", "iavf", "ice", "pch_gbe",
    # Realtek / Atheros / Attansic
    "r8169", "8139too", "8139cp", "alx", "atl1", "atl1c", "atl1e", "atl2",
    # Broadcom / Marvell
    "tg3", "bnx2", "bnx2x", "bnxt_en", "b44", "skge", "sky2", "jme",
    # VIA / SiS / NVIDIA / 3Com / old PCI
    "via-rhine", "via-velocity", "sis900", "sis190", "forcedeth", "3c59x",
    "tulip", "dmfe", "natsemi", "sundance", "ne2k-pci", "pcnet32",
    # Server / embedded / virtual (harmless on real hardware)
    "mlx4_en", "mlx5_core", "sfc", "stmmac", "stmmac-platform",
    "virtio_net", "vmxnet3",
)
PRELOAD_MODULES = INPUT_MODULES + NETWORK_MODULES


def _extract_main_initrd(source, dest):
    """Unpack the compressed cpio segment of a live initrd into ``dest``."""
    with open(source, "rb") as fh:
        data = fh.read()

    candidates = sorted(
        [
            (data.find(magic), command)
            for magic, command in INITRD_COMPRESSION
            if data.find(magic) >= 0
        ],
        key=lambda item: item[0],
    )
    if not candidates:
        raise RuntimeError("compressed initrd segment not found")

    errors = []
    for offset, command in candidates:
        decoded = subprocess.run(
            list(command), input=data[offset:],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False, timeout=180,
        )
        if decoded.returncode != 0 or not decoded.stdout:
            errors.append(
                f"{command[0]}@{offset}: "
                f"{decoded.stderr.decode('utf-8', 'replace').strip()}"
            )
            continue
        shutil.rmtree(dest, ignore_errors=True)
        os.makedirs(dest, exist_ok=True)
        result = subprocess.run(
            ["cpio", "-id", "--quiet"], input=decoded.stdout,
            cwd=dest, stderr=subprocess.PIPE, check=False, timeout=180,
        )
        if result.returncode == 0 and os.listdir(dest):
            return
        errors.append(
            f"cpio after {command[0]}@{offset}: "
            f"{result.stderr.decode('utf-8', 'replace').strip()}"
        )
    raise RuntimeError("; ".join(errors) or "compressed initrd segment not found")


def _patch_live_main_script(path):
    """Mirror live-boot's redirected boot.log to the serial console."""
    if not os.path.isfile(path):
        return False
    with open(path, "r", encoding="utf-8", errors="surrogateescape") as fh:
        content = fh.read()
    old = (
        '\texec 6>&1\n'
        '\texec 7>&2\n'
        '\texec > boot.log\n'
        '\texec 2>&1\n'
        '\ttail -f boot.log >&7 &\n'
        '\ttailpid="${!}"\n'
    )
    if old not in content or "serial_tailpid" in content:
        return False
    new = old + (
        '\t# Mirror live-boot diagnostics to the VirtualBox serial console.\n'
        '\ttail -f boot.log > /dev/ttyS0 2>/dev/null &\n'
        '\tserial_tailpid="${!}"\n'
    )
    content = content.replace(old, new, 1)
    content = content.replace(
        "\tkill ${tailpid}\n",
        "\tkill ${tailpid} ${serial_tailpid} 2>/dev/null || true\n",
        1,
    )
    with open(path, "w", encoding="utf-8", errors="surrogateescape") as fh:
        fh.write(content)
    return True


def ensure_patched_initrd(safe_name, initrd_rel):
    """Serve an initrd patched for missing root dirs and serial diagnostics.

    The source initrd stays untouched (it may be on a read-only ISO mount). The
    patch is a cpio overlay appended to a copy below ``patched/``.
    """
    if not PATCH_INITRD_ENABLE:
        return initrd_rel

    source = os.path.join(TFTP_DIR, initrd_rel)
    if not os.path.isfile(source):
        return initrd_rel
    try:
        st = os.stat(source)
        signature = (os.path.realpath(source), st.st_size, st.st_mtime_ns)
    except OSError:
        return initrd_rel

    target_rel = f"{PATCHED_INITRD_DIR_NAME}/{safe_name}/initrd.img"
    target = os.path.join(TFTP_DIR, target_rel)
    cached = INITRD_PATCH_CACHE.get((safe_name, initrd_rel))
    if cached == signature and os.path.isfile(target):
        return target_rel

    tmp = tempfile.mkdtemp(prefix="initrd-patch-", dir="/tmp/opencode")
    try:
        unpacked = os.path.join(tmp, "unpacked")
        overlay = os.path.join(tmp, "overlay")
        _extract_main_initrd(source, unpacked)

        # 1. Create the missing root directories before init-bottom runs.
        hook_rel = "scripts/init-bottom/zz-create-root-dirs"
        hook_path = os.path.join(unpacked, hook_rel)
        with open(hook_path, "w", encoding="utf-8") as fh:
            fh.write(LIVE_ROOT_DIRS_SCRIPT)
        os.chmod(hook_path, 0o755)

        order_rel = "scripts/init-bottom/ORDER"
        order_path = os.path.join(unpacked, order_rel)
        try:
            with open(order_path, "r", encoding="utf-8", errors="surrogateescape") as fh:
                order = fh.read()
        except OSError:
            order = ""
        if INITRD_BOTTOM_HOOK.strip() not in order:
            order = INITRD_BOTTOM_HOOK + order
            with open(order_path, "w", encoding="utf-8", errors="surrogateescape") as fh:
                fh.write(order)
        os.chmod(order_path, 0o644)

        # 2. Preload both PS/2 and USB input drivers so either keyboard/mouse
        # type works in the live desktop.
        modules_rel = "conf/modules"
        modules_path = os.path.join(unpacked, modules_rel)
        try:
            with open(modules_path, "r", encoding="utf-8", errors="surrogateescape") as fh:
                modules = [line.strip() for line in fh if line.strip()]
        except OSError:
            modules = []
        for module in PRELOAD_MODULES:
            if module not in modules:
                modules.append(module)
        with open(modules_path, "w", encoding="utf-8", errors="surrogateescape") as fh:
            fh.write("\n".join(modules) + "\n")
        os.chmod(modules_path, 0o644)

        # 3. Make live-boot errors visible on ttyS0 instead of only boot.log.
        patched_live = False
        for rel in (
            "usr/lib/live/boot/9990-main.sh",
            "lib/live/boot/9990-main.sh",
        ):
            if _patch_live_main_script(os.path.join(unpacked, rel)):
                patched_live = True
                break

        # 4. Build a cpio containing only the files we changed.
        changed = [hook_rel, order_rel, modules_rel]
        if patched_live:
            changed.append(rel)
        dirs = sorted({os.path.dirname(p) for p in changed if os.path.dirname(p)})
        names = []
        for directory in dirs:
            parts = directory.split(os.sep)
            for i in range(len(parts)):
                parent = os.sep.join(parts[:i + 1])
                if parent and parent not in names:
                    names.append(parent)
        for rel in changed:
            if rel not in names:
                names.append(rel)
        for rel in names:
            src = os.path.join(unpacked, rel)
            dst = os.path.join(overlay, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if os.path.isdir(src):
                os.makedirs(dst, exist_ok=True)
            else:
                shutil.copy2(src, dst)
        names_text = "".join(f"./{name}\n" for name in names)

        patch_path = os.path.join(tmp, "patch.cpio")
        with open(patch_path, "wb") as patch_out:
            result = subprocess.run(
                ["cpio", "-o", "-H", "newc", "-R", "0:0"],
                input=names_text, text=True, cwd=overlay,
                stdout=patch_out, stderr=subprocess.PIPE, check=False, timeout=60,
            )
        if result.returncode != 0:
            detail = (result.stderr or "").strip()
            print(f"  Warning: could not build initrd overlay: {detail}")
            return initrd_rel

        os.makedirs(os.path.dirname(target), exist_ok=True)
        source_size = os.path.getsize(source)
        with open(source, "rb") as src, open(target, "wb") as dst:
            shutil.copyfileobj(src, dst)
            pad = (-source_size) % 4
            if pad:
                dst.write(b"\0" * pad)
            with open(patch_path, "rb") as patch:
                shutil.copyfileobj(patch, dst)

        INITRD_PATCH_CACHE[(safe_name, initrd_rel)] = signature
        print(
            f"  Patched initrd root directories, input drivers and serial log "
            f"({os.path.getsize(target):,} bytes): {target_rel}"
        )
        return target_rel
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"  Warning: could not patch initrd: {exc}")
        return initrd_rel
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def clean_patched_initrds():
    """Remove generated initrd overlays so every run starts fresh."""
    if not os.path.isdir(PATCHED_INITRD_DIR):
        return
    print("Cleaning previously patched initrds...")
    for name in sorted(os.listdir(PATCHED_INITRD_DIR)):
        path = os.path.join(PATCHED_INITRD_DIR, name)
        print(f"  Deleting: {name}")
        _force_remove_path(path)
    INITRD_PATCH_CACHE.clear()


def unmount_iso_stream(target_dir, lazy=False):
    """Unmount one streamed ISO, falling back to a lazy unmount if busy."""
    target_dir = os.path.realpath(target_dir)
    if not _is_mounted(target_dir):
        return True

    cmd = ["umount"] + (["-l"] if lazy else []) + [target_dir]
    try:
        result = subprocess.run(
            _privilege_prefix(cmd),
            capture_output=True, text=True, check=False, timeout=30,
        )
        if result.returncode != 0 and not lazy:
            result = subprocess.run(
                _privilege_prefix(["umount", "-l", target_dir]),
                capture_output=True, text=True, check=False, timeout=30,
            )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            print(f"  Warning: could not unmount {target_dir}: {detail}")
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"  Warning: could not unmount {target_dir}: {exc}")

    still_mounted = _is_mounted(target_dir)
    if not still_mounted:
        for name, path in list(ISO_MOUNTS.items()):
            if os.path.realpath(path) == target_dir:
                ISO_MOUNTS.pop(name, None)
    return not still_mounted


def unmount_all_iso_streams(lazy=False):
    """Unmount every ISO mounted below the streaming directory."""
    root = os.path.realpath(ISO_MOUNTS_DIR)
    stale = [
        path for path in _mounted_targets()
        if path.startswith(root + os.sep)
    ]
    for path in sorted(stale):
        print(f"  Unmounting stale ISO stream: {path}")
        if unmount_iso_stream(path, lazy=lazy):
            _force_remove_path(path)
    ISO_MOUNTS.clear()
    ISO_SOURCES.clear()
    ISO_SOURCE_MODES.clear()


def mount_iso_stream(iso_name, force=False):
    """Loop-mount an ISO read-only so the host can stream it on demand.

    Returns the mounted directory, or None when loop mounting is unavailable.
    No file copy is performed: only the blocks the client requests are read.
    """
    safe_name = safe_extract_name(iso_name)
    iso_path = os.path.join(ISO_DIR, iso_name)
    target = os.path.realpath(stream_mount_dir(safe_name))

    if not os.path.isfile(iso_path):
        return None
    if _is_mounted(target):
        if not force:
            ISO_MOUNTS[safe_name] = target
            return target
        if not unmount_iso_stream(target):
            return None

    try:
        os.makedirs(target, exist_ok=True)
    except OSError as exc:
        print(f"  Cannot create ISO mount point {target}: {exc}")
        return None

    result = subprocess.run(
        _privilege_prefix(
            ["mount", "-o", "loop,ro,nosuid,nodev", iso_path, target]
        ),
        capture_output=True, text=True, check=False, timeout=60,
    )
    if result.returncode != 0 or not _is_mounted(target):
        detail = (result.stderr or result.stdout).strip()
        print(f"  Loop mount unavailable for {iso_name}: {detail}")
        return None

    ISO_MOUNTS[safe_name] = target
    print(f"  Streaming ISO from host: {iso_name} -> {target}")
    return target


def prepare_iso_source(iso_name, force=False):
    """Make an ISO available over the network with the lowest RAM footprint.

    Preferred path: loop-mount the ISO on the host and export that mount over
    NFS. Fallback path: selective extraction when loop devices are unavailable.
    """
    safe_name = safe_extract_name(iso_name)

    if ISO_STREAM_MODE in ("loop_nfs", "auto"):
        mounted = mount_iso_stream(iso_name, force=force)
        if mounted:
            # A previous fallback may have left an extracted copy; it is no
            # longer needed once the host is streaming the ISO directly.
            remove_extracted_iso(iso_name)
            ISO_SOURCES[safe_name] = mounted
            ISO_SOURCE_MODES[safe_name] = "loop_nfs"
            return safe_name
        if ISO_STREAM_MODE == "loop_nfs":
            print("  Falling back to selective extraction (loop mount failed)")

    unmount_iso_stream(stream_mount_dir(safe_name))
    extract_iso_if_needed(iso_name, force=force)
    ISO_SOURCES[safe_name] = os.path.join(EXTRACT_DIR, safe_name)
    ISO_SOURCE_MODES[safe_name] = "extract"
    return safe_name


def remove_extracted_iso(iso_name):
    """Delete the extracted directory for a single ISO."""
    safe_name = safe_extract_name(iso_name)
    target_dir = os.path.join(EXTRACT_DIR, safe_name)
    if os.path.lexists(target_dir):
        print(f"  Removing old extracted data: {safe_name}")
        _force_remove_path(target_dir)


def remove_iso_source(iso_name):
    """Release both stream and extracted sources for an ISO that was removed."""
    safe_name = safe_extract_name(iso_name)
    mount_dir = stream_mount_dir(safe_name)
    if unmount_iso_stream(mount_dir):
        _force_remove_path(mount_dir)
    ISO_SOURCES.pop(safe_name, None)
    ISO_SOURCE_MODES.pop(safe_name, None)
    remove_extracted_iso(iso_name)


def clean_all_extracted_isos():
    """Delete ALL extracted ISO directories (used on script startup)."""
    if not os.path.isdir(EXTRACT_DIR):
        return
    print("Cleaning all previously extracted ISOs...")
    for name in sorted(os.listdir(EXTRACT_DIR)):
        path = os.path.join(EXTRACT_DIR, name)
        print(f"  Deleting: {name}")
        _force_remove_path(path)
    print("  Done. All ISOs will be re-extracted fresh.\n")


def _parse_iso_list_line(line):
    """Return (name, size) from one `bsdtar -tvf` line, or None."""
    parts = line.split(None, 8)
    if len(parts) < 9:
        return None
    mode, size_text, name = parts[0], parts[4], parts[8].strip()
    if mode.startswith("d") or not size_text.isdigit():
        return None
    return name, int(size_text)


def _normalize_iso_path(name):
    if name.startswith("./"):
        return name[2:]
    return name.lstrip("/")


def _is_boot_entry(name, size):
    """Return (keep, reason). Selects only PXE-relevant ISO members."""
    path = _normalize_iso_path(name)
    low = path.lower()
    basename = os.path.basename(low)

    if any(low.startswith(prefix) for prefix in EXCLUDED_PATH_PREFIXES):
        return False, "excluded path"

    is_named_boot_file = (
        basename.startswith(BOOT_FILE_NAMES)
        or (basename.startswith("filesystem.") and
            basename.endswith((".squashfs", ".img", ".ext4", ".ext2")))
    )
    in_boot_tree = any(low.startswith(prefix) for prefix in BOOT_PATH_PREFIXES)

    if is_named_boot_file:
        return True, "boot file"
    if in_boot_tree:
        max_bytes = MAX_EXTRACT_FILE_MB * 1024 * 1024
        if size <= max_bytes:
            return True, "boot directory file"
        return False, "large optional file"
    return False, "not needed"


def list_iso_entries(iso_path):
    """List ISO members with sizes using bsdtar. Returns None on failure."""
    try:
        result = subprocess.run(
            ["bsdtar", "-tvf", iso_path],
            capture_output=True, text=True, check=False,
        )
    except OSError as exc:
        print(f"  Warning: cannot list ISO with bsdtar: {exc}")
        return None
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        print(f"  Warning: bsdtar listing failed ({result.returncode}): {detail}")
        return None
    entries = []
    for line in result.stdout.splitlines():
        parsed = _parse_iso_list_line(line)
        if parsed:
            entries.append(parsed)
    return entries


def select_iso_entries(entries):
    """Choose the small subset of ISO files required for network boot."""
    selected, skipped = [], []
    for name, size in entries:
        keep, _ = _is_boot_entry(name, size)
        (selected if keep else skipped).append((name, size))

    if not selected and entries:
        # Unknown ISO layout: keep non-excluded files rather than producing an
        # empty menu. Explicit full mode is still available via .env.
        selected = [
            (name, size) for name, size in entries
            if not _normalize_iso_path(name).lower().startswith(
                EXCLUDED_PATH_PREFIXES
            )
        ]
        skipped = [e for e in entries if e not in selected]
        print("  Warning: no standard boot files found; using all non-excluded files")

    selected_bytes = sum(size for _, size in selected)
    skipped_bytes = sum(size for _, size in skipped)
    print(
        f"  Selective extraction: {len(selected)} files "
        f"({selected_bytes / 1024 / 1024:.1f} MiB); "
        f"skipping {len(skipped)} files ({skipped_bytes / 1024 / 1024:.1f} MiB)"
    )
    return selected


def extract_iso_if_needed(iso_name, force=False):
    """Extract only the ISO boot files, showing per-file progress.

    Selective extraction is the default. It avoids copying the 1.8 GB unused
    payload squashfs on the megabot ISO, which exhausted host RAM/page cache
    and made extraction look like an OOM. Set PXE_EXTRACT_FULL_ISO=true only
    if an unusual ISO needs every file.
    """
    iso_path = os.path.join(ISO_DIR, iso_name)
    safe_name = safe_extract_name(iso_name)
    target_dir = os.path.join(EXTRACT_DIR, safe_name)
    marker = os.path.join(target_dir, ".done")
    marker_mode = (
        "full-v1" if EXTRACT_FULL_ISO
        else f"selective-v1:{MAX_EXTRACT_FILE_MB}MB"
    )

    try:
        with open(marker, "r", encoding="utf-8") as fh:
            marker_ok = fh.read().strip() == marker_mode
    except OSError:
        marker_ok = False
    if marker_ok and not force:
        return safe_name

    if os.path.lexists(target_dir):
        print(f"  Removing old extracted data: {safe_name}")
        _force_remove_path(target_dir)

    try:
        os.makedirs(target_dir, exist_ok=True)
    except OSError as exc:
        print(f"  Error: cannot create {target_dir}: {exc}")
        return safe_name

    print(f"\nExtracting boot files from {iso_name} for low-RAM PXE...")
    print(f"  Source: {iso_path}")
    print(f"  Target: {target_dir}")
    print(f"  Mode:   {'full ISO' if EXTRACT_FULL_ISO else 'selective'}")

    entries = list_iso_entries(iso_path)
    selected = None
    if entries is not None:
        if EXTRACT_FULL_ISO:
            selected = [(name, size) for name, size in entries]
        else:
            selected = select_iso_entries(entries)

    list_file = None
    try:
        if selected is not None:
            fd, list_file = tempfile.mkstemp(prefix="pxe-iso-list-", suffix=".txt")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write("\n".join(name for name, _ in selected) + "\n")

        cmd = ["bsdtar", "-xf", iso_path, "-C", target_dir, "-v"]
        if list_file:
            cmd += ["-T", list_file]

        total = len(selected) if selected is not None else None
        print("  Files:")
        start_time = time.time()
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, bufsize=1,
        )
        count = 0
        assert proc.stdout is not None
        for line in proc.stdout:
            message = line.rstrip()
            if not message:
                continue
            count += 1
            prefix = f"    [{count}/{total}] " if total else f"    [{count}] "
            print(prefix + message)
        returncode = proc.wait()
        elapsed = time.time() - start_time

        if returncode != 0:
            print(f"  Warning: bsdtar exited with code {returncode}")
            _force_remove_path(target_dir)
            return safe_name

        # ISO9660 archives can carry read-only modes. Keep extracted files
        # writable so a later cleanup never needs root privileges.
        for root, dirs, files in os.walk(target_dir):
            for dirname in dirs:
                try:
                    os.chmod(os.path.join(root, dirname), 0o755)
                except OSError:
                    pass
            for filename in files:
                try:
                    os.chmod(os.path.join(root, filename), 0o644)
                except OSError:
                    pass

        with open(marker, "w", encoding="utf-8") as fh:
            fh.write(marker_mode)
        print(f"  ✓ Extraction complete in {elapsed:.1f}s\n")
    except OSError as exc:
        print(f"  Error during extraction: {exc}")
        _force_remove_path(target_dir)
    finally:
        if list_file and os.path.exists(list_file):
            try:
                os.remove(list_file)
            except OSError:
                pass

    return safe_name


def prepare_tinycore_http_list(safe_name):
    """Write an HTTP-fetchable onboot list for Tiny Core / CorePlus.

    The stock ``cde`` boot code scans a local CD-ROM. For a network boot, the
    initramfs supports ``httplist`` instead, but each list entry must be a
    full path relative to the HTTP root. ISO9660 also renames names such as
    ``bzip2-lib.tcz`` to ``BZIP2_LIB.TCZ``, so match case-insensitively and
    normalize separators.
    """
    base_dir = iso_source_dir(safe_name)
    cde_dir = os.path.join(base_dir, "cde")
    optional_dir = os.path.join(cde_dir, "optional")
    onboot = os.path.join(cde_dir, "onboot.lst")
    if not (os.path.isfile(onboot) and os.path.isdir(optional_dir)):
        return None

    def key(value):
        return re.sub(r"[^a-z0-9]", "", value.lower())

    by_key = {}
    for name in os.listdir(optional_dir):
        if name.lower().endswith(".tcz"):
            by_key[key(name)] = name

    entries = []
    with open(onboot, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            name = line.strip()
            if not name or name.startswith("#"):
                continue
            actual = by_key.get(key(name))
            if actual is None:
                continue
            entries.append(
                f"{iso_source_rel(safe_name)}/cde/optional/{actual}"
            )

    if not entries:
        return None

    # Keep generated lists outside the read-only extracted/ tree. The HTTP
    # server serves the project root, so this path is directly fetchable.
    rel = f"tinycore-lists/{safe_name}/onboot.lst"
    path = os.path.join(TFTP_DIR, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(entries) + "\n")
    print(f"    Tiny Core extensions: {len(entries)} in {rel}")
    return rel


def nfs_network() -> str:
    """Client subnet allowed to mount the extracted live media."""
    if NFS_CLIENT_NETWORK:
        return NFS_CLIENT_NETWORK
    try:
        return str(ipaddress.ip_network(f"{SERVER_IP}/24", strict=False))
    except ValueError:
        return "192.168.1.0/24"


def add_nfs_export(path: str) -> bool:
    """Export an extracted live directory read-only for NFS network boot.

    A runtime export (no /etc/exports edit) is enough: it lives until the
    server is stopped or the host reboots. Returns False when NFS is not
    available, so callers can fall back to fetch=.
    """
    global NFS_EXPORTS
    path = os.path.realpath(path)
    try:
        os.makedirs(path, exist_ok=True)
    except OSError as exc:
        print(f"    NFS media directory unavailable: {path}: {exc}")
        return False
    if path in NFS_EXPORTS:
        return True

    net = nfs_network()
    try:
        probe = subprocess.run(
            ["rpcinfo", "-p", "127.0.0.1"], capture_output=True, text=True, timeout=5
        )
        if "2049" not in probe.stdout:
            print("    NFS server not running; live ISOs will use fetch= fallback")
            return False
        result = subprocess.run(
            _privilege_prefix(
                [
                    "exportfs",
                    "-o", "ro,no_root_squash,no_subtree_check",
                    f"{net}:{path}",
                ]
            ),
            capture_output=True,
            text=True,
            timeout=10,
        )
        if result.returncode != 0:
            print(f"    NFS export failed: {result.stderr.strip()}")
            return False
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"    NFS export unavailable: {exc}")
        return False

    NFS_EXPORTS[path] = f"{net}:{path}"
    print(f"    Low-RAM live media via NFS: {SERVER_IP}:{path}")
    return True


def remove_nfs_exports() -> None:
    for path, spec in list(NFS_EXPORTS.items()):
        try:
            subprocess.run(
                _privilege_prefix(["exportfs", "-u", spec]),
                capture_output=True, text=True, timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            pass
        NFS_EXPORTS.pop(path, None)


def fetch_media_params(squashfs_rel):
    """Return the high-RAM HTTP fetch parameters for a live squashfs."""
    return [f"fetch=http://{SERVER_IP}:{HTTP_PORT}/{squashfs_rel}"]


def find_squashfs_rel(safe_name):
    """Return the TFTP-relative path of a live squashfs, if any."""
    base_dir = iso_source_dir(safe_name)
    for root, _, files in os.walk(base_dir):
        if "filesystem.squashfs" in files:
            return os.path.relpath(
                os.path.join(root, "filesystem.squashfs"), TFTP_DIR
            )
    return None


def replace_media_with_fetch(append_args, squashfs_rel):
    """Swap NFS/iSCSI/httpfs media tokens for the high-RAM fetch fallback."""
    media_prefixes = (
        "netboot=", "nfsroot=", "nfsopts=", "httpfs=", "fetch=", "iscsi=",
    )
    kept = [
        token for token in append_args.split()
        if not token.startswith(media_prefixes)
    ]
    return " ".join(kept + fetch_media_params(squashfs_rel))


def build_live_media_params(safe_name, squashfs_rel, iso_name=""):
    """Choose low-RAM network media for a live ISO.

    NFS is preferred because the client initrds used here contain nfsmount and
    the NFS kernel modules but not httpfs2. It mounts the live tree in place,
    so the 300-500 MB squashfs is never copied into client RAM. With loop_nfs
    mode this tree is the host's read-only ISO mount, not an extracted copy.
    """
    name_low = (iso_name or safe_name).lower()

    if "clonezilla" in name_low and CLONEZILLA_ISCSI_TARGET:
        media = f"iscsi={ISCSI_PORTAL};{CLONEZILLA_ISCSI_TARGET}"
        print(f"    Clonezilla media via iSCSI: {media}")
        return [media], "iSCSI"

    if LIVE_STREAM_MODE in ("nfs", "both") and NFS_MEDIA_ENABLE:
        export_path = os.path.abspath(iso_source_dir(safe_name))
        if add_nfs_export(export_path):
            params = [
                "netboot=nfs",
                f"nfsroot={SERVER_IP}:{export_path}",
            ]
            if NFS_MEDIA_OPTIONS:
                params.append(f"nfsopts={NFS_MEDIA_OPTIONS}")
            return params, "NFS (low RAM)"

    if LIVE_STREAM_MODE == "httpfs":
        url = f"http://{SERVER_IP}:{HTTP_PORT}/{squashfs_rel}"
        print(f"    Live ISO media via HTTP FUSE: {url}")
        return [f"httpfs={url}"], "HTTP FUSE (low RAM)"

    # "fetch", "both" with no NFS, or NFS failure: keep a working fallback.
    params = fetch_media_params(squashfs_rel)
    print(f"    Live ISO media via HTTP fetch: {params[0]} (high RAM)")
    return params, "HTTP fetch (high RAM)"


def live_boot_append(safe_name, initrd_rel, squashfs_rel, iso_name="", extra=None):
    """Build a boot=live command line with low-memory defaults."""
    media_params, media_kind = build_live_media_params(
        safe_name, squashfs_rel, iso_name
    )
    params = [
        f"initrd={initrd_rel}",
        "boot=live",
        "union=overlay",
        "components",
        # bare "dhcp" forces networking; "ip=dhcp" is parsed as a static
        # address by live-boot and must not be used here.
        "dhcp",
        "net.ifnames=0",
        # Do NOT pin ethdevice=eth0: on machines with more than one NIC (or
        # when the live kernel names it enp0s3/eth1) live-boot then never
        # configures an address. Let live-boot pick the interface that PXE
        # already obtained its lease on.
        f"overlay-size={LIVE_OVERLAY_SIZE}",
        f"ramdisk-size={LIVE_RAMDISK_SIZE}",
        "nopersistence",
        "noswap",
    ] + media_params + ["ro", "quiet"]
    if extra:
        params += list(extra)
    print(f"    Live ISO detected: {media_kind}")
    return " ".join(params)


def detect_boot_params(safe_name):
    """Detect kernel/initrd and generate correct PXE boot parameters.

    Handles:
      - Debian/Ubuntu Live ISOs (filesystem.squashfs via HTTP fetch)
      - Clonezilla Live (needs extra ocs_* parameters)
      - Debian installer / netinst (uses bundled netboot kernel/initrd)
      - Tiny Core / CorePlus (core.gz plus extensions via httplist)
    """
    base_dir = iso_source_dir(safe_name)
    kernel_candidates = []
    initrd_candidates = []
    squashfs_rel = None

    for root, _, files in os.walk(base_dir):
        for f in files:
            rel = os.path.relpath(os.path.join(root, f), TFTP_DIR)
            fl = f.lower()
            if fl.startswith("vmlinuz") or fl == "linux":
                kernel_candidates.append(rel)
            elif fl.startswith("initrd") or fl.startswith("initramfs") or fl == "core.gz":
                initrd_candidates.append(rel)
            elif fl == "filesystem.squashfs":
                squashfs_rel = rel

    # Skip bootloaders meant for other purposes (Xen domU, GTK installer,
    # package pools) and prefer the standard install/live directories.
    def pick(candidates):
        bad = ("/pool/", "/xen/", "/gtk/", "/efi/", "/boot/grub/")
        good = [c for c in candidates if not any(b in c.lower() for b in bad)]
        if not good:
            good = candidates
        preferred = ("live", "casper", "install.amd", "install.386", "install/", "boot/")
        def rank(c):
            low = c.lower()
            for i, pref in enumerate(preferred):
                if "/" + pref in low:
                    return (i, len(c))
            return (len(preferred), len(c))
        return sorted(good, key=rank)[0] if good else None

    kernel_rel = pick(kernel_candidates)
    initrd_rel = pick(initrd_candidates)

    if not (kernel_rel and initrd_rel):
        return None

    initrd_arg = f"initrd={initrd_rel}"
    name_low = safe_name.lower()

    # ── Live ISO with squashfs (Debian Live, Ubuntu Live, Clonezilla) ──
    if squashfs_rel:
        extra = []
        if "clonezilla" in name_low:
            # Clonezilla needs its own set of parameters
            extra += [
                "config",
                "username=user",
                "ocs_live_batch=no",
                "ocs_live_run=ocs-live-general",
                "nodmraid",
                "nomodeset",
            ]
        else:
            extra += ["config", "noprompt"]

        append = live_boot_append(
            safe_name, initrd_rel, squashfs_rel, iso_name=safe_name, extra=extra
        )
        print("    Network: dhcp (initramfs will configure networking)")
        return kernel_rel, append

    # ── Debian installer / netinst (no squashfs) ──
    # Use the kernel/initrd from the ISO itself. The netboot/ directory has
    # been removed, so all installer ISOs follow the generic path below.
    initrd_low = initrd_rel.lower()

    # ── Tiny Core / CorePlus (uses core.gz) ──
    if initrd_rel.lower().endswith("core.gz"):
        print(f"    TinyCore-style ISO detected: {initrd_rel}")
        append = f"{initrd_arg} quiet waitusb=5 showapps"
        list_rel = prepare_tinycore_http_list(safe_name)
        if list_rel:
            # :no-ping skips pinging "host:port" (which would never resolve).
            append += (
                f" httplist={SERVER_IP}:{HTTP_PORT}/{list_rel}:no-ping"
            )
        if "coreplus" in name_low:
            append += " desktop=flwm_topside"
        elif "tinycore" in name_low:
            append += " desktop=flwm"
        return kernel_rel, append

    # ── Other installer ISOs (Debian netinst etc.) ──
    # debian-installer reads "ip=dhcp" from the kernel command line; a bare
    # "dhcp" is a live-boot token and is ignored here, leaving eth0 unconfigured.
    print(f"    Installer ISO detected: {initrd_rel}")
    return kernel_rel, f"{initrd_arg} vga=normal ip=dhcp --- quiet"


def generate_pxe_menu(force_extract=None):
    force_extract = force_extract or set()
    isos = sorted(
        [f for f in os.listdir(ISO_DIR) if f.lower().endswith(".iso")]
    )
    boot_infos = {}

    # ── Prepare per-ISO metadata for the 4 boot options ───────────────────────
    # Every ISO gets four menu entries: direct ISO boot, streaming ISO,
    # extracted ISO (low-RAM) and ramdisk (memdisk) boot.
    iso_meta = []
    for idx, iso in enumerate(isos):
        iso_path = os.path.join(ISO_DIR, iso)
        size_mb = os.path.getsize(iso_path) / (1024 * 1024)
        safe_name = prepare_iso_source(iso, force=(iso in force_extract))
        source_rel = iso_source_rel(safe_name)
        streamed = ISO_SOURCE_MODES.get(safe_name) == "loop_nfs"
        squashfs_rel = find_squashfs_rel(safe_name)

        boot_info = detect_boot_params(safe_name)
        if boot_info:
            kernel_rel, append_args = boot_info
            boot_infos[iso] = boot_info
        else:
            # Sensible default for live ISOs when detection is inconclusive.
            kernel_rel = f"{source_rel}/live/vmlinuz"
            append_args = (
                f"initrd={source_rel}/live/initrd.img boot=live "
                "union=overlay components dhcp net.ifnames=0 ethdevice=eth0 "
                f"overlay-size={LIVE_OVERLAY_SIZE} ramdisk-size={LIVE_RAMDISK_SIZE} "
                "nopersistence noswap ro quiet console=ttyS0,115200"
            )

        # Patch the initrd for network root when a live squashfs is present.
        initrd_match = re.search(r"(?:^|\s)initrd=(\S+)", append_args)
        initrd_rel = initrd_match.group(1) if initrd_match else None
        stream_append = append_args
        if squashfs_rel and initrd_rel:
            patched = ensure_patched_initrd(safe_name, initrd_rel)
            if patched != initrd_rel:
                stream_append = (
                    append_args[: initrd_match.start(1)]
                    + patched
                    + append_args[initrd_match.end(1):]
                )

        # Streaming uses the host-side loop mount; extracted uses the
        # selective-extraction tree. Both point at the same relative layout.
        extracted_prefix = f"extracted/{safe_name}"
        streamed_prefix = f"iso-mounted/{safe_name}"
        extracted_kernel = kernel_rel.replace(source_rel, extracted_prefix, 1)
        extracted_append = append_args.replace(source_rel, extracted_prefix)
        streaming_kernel = kernel_rel.replace(source_rel, streamed_prefix, 1)
        streaming_append = stream_append.replace(source_rel, streamed_prefix)

        iso_meta.append({
            "idx": idx,
            "iso": iso,
            "safe_name": safe_name,
            "size_mb": size_mb,
            "streamed": streamed,
            "extracted_kernel": extracted_kernel,
            "extracted_append": extracted_append,
            "streaming_kernel": streaming_kernel,
            "streaming_append": streaming_append,
        })

    # Direct ISO boot options have been removed from both menus.

    # ── Legacy BIOS config (syslinux/pxelinux) ───────────────────────────────
    default_label = f"streaming_iso_0" if isos else "local"
    legacy_lines = [
        "UI menu.c32",
        "SERIAL 0 115200",
        "PROMPT 0",
        "TIMEOUT 50",
        "",
        "MENU TITLE Peoplebot-Megabot OS Installer (Legacy BIOS)",
        "",
        "LABEL local",
        "    MENU LABEL Boot from Local Hard Drive",
        "    LOCALBOOT 0",
        "",
    ]

    if not isos:
        legacy_lines.extend([
            "LABEL local",
            "    MENU LABEL Boot from Local Hard Drive",
            "    LOCALBOOT 0",
            "",
        ])

    for meta in iso_meta:
        idx = meta["idx"]
        iso = meta["iso"]

        legacy_lines.extend([
            f"LABEL streaming_iso_{idx}",
            f"    MENU LABEL {iso} - Streaming ISO Boot",
            f"    KERNEL {meta['streaming_kernel']}",
            f"    APPEND {meta['streaming_append']}",
            "",
            f"LABEL ramdisk_iso_{idx}",
            f"    MENU LABEL {iso} - ISO Load to RAM (Memdisk)",
            "    KERNEL memdisk",
            f"    INITRD ../isos/{iso}",
            "    APPEND iso raw",
            "",
        ])

    legacy_lines.extend([
        "SEPARATOR",
        f"DEFAULT {default_label}",
    ])

    # Write legacy BIOS config
    with open(CFG_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(legacy_lines))

    # Generate UEFI x86_64 config using iPXE - 2 boot options per ISO.
    uefi_lines = [
        "# iPXE UEFI Boot Menu for Peoplebot-Megabot OS Installer",
        "",
        "# Boot options per ISO: streaming ISO and ramdisk (memdisk) boot.",
        "",
        "menu select",
        "",
        "# Boot from Local Hard Drive",
        'item --key 1 "Boot from Local Hard Drive"',
        "chain --sda1 || echo Local boot failed",
        "",
    ]

    key = 2
    for meta in iso_meta:
        idx = meta["idx"]
        iso = meta["iso"]
        quoted = quote(iso)
        server_ip = SERVER_IP
        http_port = HTTP_PORT

        # Streaming ISO boot via iPXE (kernel/initrd over HTTP + NFS media).
        kernel_url = (
            f"http://{server_ip}:{http_port}/{quote(meta['streaming_kernel'])}"
        )
        uefi_lines.extend([
            f"# {iso} - Streaming ISO Boot",
            f'item --key {key} "{iso} - Streaming ISO Boot"',
            f"kernel {kernel_url} {meta['streaming_append']}",
            "boot || echo Streaming ISO boot failed",
            "",
        ])
        key += 1

        # Ramdisk (memdisk) boot via iPXE - load the whole ISO into RAM.
        iso_url = f"http://{server_ip}:{http_port}/isos/{quoted}"
        uefi_lines.extend([
            f"# {iso} - ISO Load to RAM (Memdisk)",
            f'item --key {key} "{iso} - ISO Load to RAM (Memdisk)"',
            "kernel memdisk iso raw",
            f"initrd {iso_url}",
            "boot || echo Ramdisk ISO boot failed",
            "",
        ])
        key += 1

    # Netboot Online has been removed from both BIOS and UEFI menus.

    uefi_lines.append("# Press ESC to enter iPXE shell")
    uefi_lines.append("esc")
    uefi_lines.append("")

    with open(os.path.join(TFTP_DIR, "uefi_menu.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(uefi_lines))

    print("Generated legacy BIOS config and UEFI menu")


class ReuseAddrTCPServer(TCPServer):
    allow_reuse_address = True


def start_http_server():
    """Start the HTTP server for squashfs streaming.

    Any process holding the HTTP port is killed first, then the server binds
    with SO_REUSEADDR to handle TIME_WAIT state.
    """
    global http_server, http_server_error

    kill_http_port_processes()

    # Create server with allow_reuse_address set True
    # This sets SO_REUSEADDR to handle TIME_WAIT state
    try:
        server = ReuseAddrTCPServer(("0.0.0.0", HTTP_PORT), QuietHandler)
    except Exception as exc:
        http_server_error = exc
        print(f"HTTP server failed to start on port {HTTP_PORT}: {exc}")
        return

    http_server = server
    print(
        f"HTTP server streaming extracted boot files on port {HTTP_PORT}..."
    )
    print(
        f"Post-install guest setup: "
        f"curl -fsSL {GUEST_BASE_URL}/setup-peoplebot-guest.sh | sudo bash"
    )
    try:
        server.serve_forever()
    except Exception as exc:
        http_server_error = exc
    finally:
        server.server_close()
        if http_server is server:
            http_server = None


class QuietHandler(SimpleHTTPRequestHandler):

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=TFTP_DIR, **kwargs)

    def log_message(self, format, *args):
        if args and "/health" in str(args):
            return
        super().log_message(format, *args)

    @staticmethod
    def _mime_for(filename):
        if filename.endswith(".ipxe") or filename.endswith(".sh"):
            return "text/x-shellscript; charset=utf-8"
        if filename.endswith(".iso"):
            return "application/octet-stream"
        if filename.endswith(".txt"):
            return "text/plain; charset=utf-8"
        if filename.endswith(".gz") or filename.endswith(".tar.gz"):
            return "application/gzip"
        return "application/octet-stream"

    def _bundle_asset(self, url_path):
        """Return a real path served from the bundle root, or None."""
        if url_path in HTTP_ASSETS:
            return HTTP_ASSETS[url_path][0]
        if url_path.startswith("/isos/") and len(url_path) > len("/isos/"):
            name = unquote(url_path[len("/isos/"):])
            # Only a single path component is allowed (no traversal).
            if "/" in name or name in (".", ".."):
                return None
            candidate = os.path.join(ROOT_ISO_DIR, name)
            if os.path.commonpath(
                [os.path.realpath(candidate), os.path.realpath(ROOT_ISO_DIR)]
            ) != os.path.realpath(ROOT_ISO_DIR):
                return None
            return candidate
        return None

    @staticmethod
    def _guest_config_preamble():
        """Export the .env guest settings into the script sent to clients.

        A `curl | bash` client has no copy of this bundle, so the only way for
        it to honour the same .env file is to carry the values with the script.
        """
        lines = [
            "#!/usr/bin/env bash",
            "# Generated by isolisting.py from the host's .env - do not edit.",
            "export GUEST_CONFIG_LOADED=1",
        ]
        for key in GUEST_ENV_KEYS:
            lines.append(f"export {key}={shlex.quote(os.getenv(key, ''))}")
        return ("\n".join(lines) + "\n").encode("utf-8")

    def _serve_bundle_asset(self, head_only=False):
        url_path = urlsplit(self.path).path
        filename = self._bundle_asset(url_path)
        if filename is None:
            return False
        if not os.path.isfile(filename):
            self.send_error(404, f"Not found: {url_path}")
            return True
        content_type = HTTP_ASSETS.get(url_path, (None, None))[1] \
            or self._mime_for(filename)
        preamble = (
            self._guest_config_preamble()
            if url_path == "/setup-peoplebot-guest.sh" else b""
        )
        try:
            size = len(preamble) + os.path.getsize(filename)
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(size))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if not head_only:
                if preamble:
                    self.wfile.write(preamble)
                with open(filename, "rb") as fh:
                    shutil.copyfileobj(fh, self.wfile, 1024 * 1024)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except OSError as exc:
            print(f"HTTP asset error for {url_path}: {exc}")
        return True

    def do_GET(self):
        if self._serve_bundle_asset():
            return
        super().do_GET()

    def do_HEAD(self):
        if self._serve_bundle_asset(head_only=True):
            return
        super().do_HEAD()


def run_server():
    """Start all services and watch the ISO directory until stopped."""
    global http_thread

    # 1. Pop up password dialog and start dnsmasq BEFORE anything else
    start_dnsmasq_with_gui_auth()

    os.makedirs(ISO_DIR, exist_ok=True)
    os.makedirs(EXTRACT_DIR, exist_ok=True)
    os.makedirs(CFG_DIR, exist_ok=True)

    # Remove stale loop mounts first: renaming a directory that still contains
    # a mount fails with EBUSY.
    unmount_all_iso_streams()

    # Previous runs may have created these as root. Fix ownership before any
    # cleanup/extraction/menu write so an unprivileged run cannot leave stale
    # extracted files behind.
    ensure_writable_dirs()
    normalize_iso_files()

    # Delete all extracted ISOs and generated initrd overlays so every ISO is
    # prepared fresh with the active mode.
    clean_all_extracted_isos()
    clean_patched_initrds()

    # 2. Ensure necessary boot files are present
    print("Checking and downloading necessary PXE boot files...")
    ensure_boot_files()
    ensure_repo_ownership()

    # 3. Start HTTP server for squashfs streaming
    http_thread = threading.Thread(target=start_http_server, daemon=True)
    http_thread.start()

    # Wait until the server object exists so cleanup can shut it down even if
    # a signal arrives immediately after the thread is launched.
    deadline = time.time() + 10
    while http_server is None and http_server_error is None and time.time() < deadline:
        time.sleep(0.1)
    if http_server_error is not None:
        print(f"  Warning: HTTP streaming unavailable: {http_server_error}")

    # 4. Watch ISOs folder and update PXE menu
    # Track (size, mtime) per ISO so we can detect added, replaced or removed ISOs
    last_iso_sigs = None
    print(f"Watching {ISO_DIR} for ISOs (Ctrl+C to stop all services)...")
    while True:
        if dnsmasq_proc is None or dnsmasq_proc.poll() is not None:
            print("dnsmasq stopped unexpectedly. Exiting.")
            break

        # A symlink may be dropped into isos/ at any time by another tool.
        # Normalize it immediately so the menu and NFS export always use a
        # real regular file owned by the repo user.
        normalize_iso_files()
        current_sigs = get_iso_signatures()
        if current_sigs != last_iso_sigs:
            force_extract = set()

            if last_iso_sigs is not None:
                # New or replaced ISO -> delete its old extracted data and re-extract
                for name, sig in current_sigs.items():
                    if name not in last_iso_sigs:
                        print(f"New ISO detected: {name}")
                        force_extract.add(name)
                    elif last_iso_sigs[name] != sig:
                        print(f"ISO changed (replaced): {name}")
                        force_extract.add(name)

                # Removed ISO -> delete its extracted data too
                for name in last_iso_sigs:
                    if name not in current_sigs:
                        print(f"ISO removed: {name}")
                        remove_iso_source(name)

            # On first run all ISOs are freshly extracted (dirs were cleaned on start)
            generate_pxe_menu(force_extract=force_extract)
            ensure_repo_ownership()
            last_iso_sigs = current_sigs
        time.sleep(2)


def _read_lock_pid():
    """Read the PID of the instance that currently owns the lock."""
    try:
        with open(SERVER_LOCK_PATH, encoding="utf-8") as fh:
            return int(fh.read().strip())
    except (OSError, ValueError):
        return None


def kill_lock_holder():
    """Stop the live instance recorded in the lock file, TERM then KILL."""
    pid = _read_lock_pid()
    if not pid or pid == os.getpid() or not _pid_alive(pid):
        return
    print(f"Another PXE server instance is running (PID {pid}); stopping it...")
    _kill_targets([pid], "TERM")
    deadline = time.time() + 5
    while time.time() < deadline and _pid_alive(pid):
        time.sleep(0.1)
    if _pid_alive(pid):
        print(f"  Forcing PID {pid} to stop...")
        _kill_targets([pid], "KILL")
        time.sleep(0.5)


def acquire_single_instance_lock(quiet=False):
    """Prevent two launchers from fighting over dnsmasq, NFS and HTTP."""
    global SERVER_LOCK_FD
    try:
        fd = os.open(SERVER_LOCK_PATH, os.O_CREAT | os.O_RDWR, 0o666)
        # A previous root-run server may have left the lock file root-owned.
        # chmod then fails with EPERM for a normal user, so it must never be
        # allowed to abort lock acquisition; the flock below is what matters.
        try:
            os.chmod(SERVER_LOCK_PATH, 0o666)
        except OSError:
            pass
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        try:
            os.close(fd)
        except (OSError, UnboundLocalError):
            pass
        if not quiet:
            print("Another PXE server instance is already running. Exiting.")
        return False
    SERVER_LOCK_FD = fd
    os.ftruncate(fd, 0)
    os.write(fd, f"{os.getpid()}\n".encode("utf-8"))
    return True


def main():
    """Run the server with cleanup guaranteed on exit, signal or crash."""
    global cleanup_done

    # Startup: clear any server process left behind by an earlier run before
    # taking the lock. This guarantees a fresh, single PXE server every time.
    kill_existing_isolisting_instances()
    kill_stale_service_processes()

    locked = acquire_single_instance_lock(quiet=True)
    if not locked:
        # The lock is held by a live instance that cmdline matching did not
        # recognise. Kill the PID recorded in the lock file and retry.
        kill_lock_holder()
        kill_stale_service_processes()
        locked = acquire_single_instance_lock(quiet=True)
    if not locked:
        print("Could not take the PXE server lock. Exiting.")
        return

    cleanup_done = False
    atexit.register(cleanup)
    sys.excepthook = _excepthook

    for exit_signal in (
        getattr(signal, "SIGINT", None),
        getattr(signal, "SIGTERM", None),
        getattr(signal, "SIGHUP", None),
        getattr(signal, "SIGQUIT", None),
    ):
        if exit_signal is None:
            continue
        try:
            signal.signal(exit_signal, _handle_exit_signal)
        except (OSError, ValueError):
            pass

    try:
        run_server()
    except SystemExit:
        raise
    finally:
        cleanup()


if __name__ == "__main__":
    main()
