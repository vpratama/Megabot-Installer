"""Responder ProxyDHCP pasif untuk klien Etherboot/Patrolbot dan PXE."""

from __future__ import annotations

import fcntl
import select
import socket
import struct
import threading
import time
from pathlib import Path

from ..model.constants import (
    DHCP_ACK,
    DHCP_DISCOVER,
    DHCP_INFORM,
    DHCP_MAGIC_COOKIE,
    DHCP_OFFER,
    DHCP_OPTION_END,
    DHCP_OPTION_PAD,
    DHCP_OPT_ARCH,
    DHCP_OPT_BOOTFILE,
    DHCP_OPT_MESSAGE_TYPE,
    DHCP_OPT_PXE_GUID,
    DHCP_OPT_SERVER_IDENTIFIER,
    DHCP_OPT_TFTP_SERVER,
    DHCP_OPT_USER_CLASS,
    DHCP_OPT_VENDOR_CLASS,
    DHCP_OPT_VENDOR_ENCAP,
    DHCP_REQUEST,
    PXELINUX_LOADER,
    PROXY_DHCP_LOG,
)
from ..model.state import state
from ..view.console import warn

_UDP_DHCP_SERVER_PORT = 67
_UDP_DHCP_CLIENT_PORT = 68
_ETH_P_ALL = 0x0003
_ETHERTYPE_IPV4 = 0x0800
_ETHERTYPE_VLAN = 0x8100
_IP_PROTO_UDP = 17
_SIOCGIFHWADDR = 0x8927
_PACKET_OUTGOING = getattr(socket, "PACKET_OUTGOING", 4)


def _dhcp_option(code: int, value: bytes) -> bytes:
    """Kembalikan satu opsi DHCP dalam bentuk kode/panjang/nilai."""
    return bytes((code, len(value))) + value


def _parse_dhcp_options(blob: bytes) -> dict[int, list[bytes]]:
    """Urai blok opsi DHCP, mengumpulkan opsi berulang sesuai urutan."""
    options: dict[int, list[bytes]] = {}
    i = 0
    while i < len(blob):
        code = blob[i]
        i += 1
        if code == DHCP_OPTION_PAD:
            continue
        if code == DHCP_OPTION_END:
            break
        if i >= len(blob):
            break
        length = blob[i]
        i += 1
        if i + length > len(blob):
            break
        options.setdefault(code, []).append(blob[i:i + length])
        i += length
    return options


def _parse_dhcp_packet(data: bytes):
    """Urai field yang dibutuhkan untuk memutuskan balasan ProxyDHCP.

    Mengembalikan None untuk paket non-DHCP/BOOTREQUEST. Overload opsi 52
    ditangani sehingga klien yang menaruh opsi di field file/sname tetap
    dikenali.
    """
    if len(data) < 240 or data[0] != 1 or data[236:240] != DHCP_MAGIC_COOKIE:
        return None

    options = _parse_dhcp_options(data[240:])
    overload_values = options.get(52, [])
    overload = overload_values[0][0] if overload_values and overload_values[0] else 0
    if overload & 0x01:
        blob = data[108:236]
        if blob[:4] == DHCP_MAGIC_COOKIE:
            blob = blob[4:]
        for code, values in _parse_dhcp_options(blob).items():
            options.setdefault(code, []).extend(values)
    if overload & 0x02:
        blob = data[44:108]
        if blob[:4] == DHCP_MAGIC_COOKIE:
            blob = blob[4:]
        for code, values in _parse_dhcp_options(blob).items():
            options.setdefault(code, []).extend(values)

    msg_type_values = options.get(DHCP_OPT_MESSAGE_TYPE, [])
    msg_type = msg_type_values[0][0] if msg_type_values else 0
    return {
        "htype": data[1] or 1,
        "hlen": data[2] or 6,
        "xid": data[4:8],
        "flags": struct.unpack("!H", data[10:12])[0],
        "ciaddr": data[12:16],
        "yiaddr": data[16:20],
        "siaddr": data[20:24],
        "giaddr": data[24:28],
        "chaddr": data[28:44],
        "options": options,
        "msg_type": msg_type,
    }


def _describe_dhcp_request(packet: dict):
    """Kembalikan (apakah_pxe, kelas_vendor, kelas_pengguna, ada_arsitektur, klien_lama)."""
    vendor = b"".join(packet["options"].get(DHCP_OPT_VENDOR_CLASS, [])).decode(
        "latin-1", errors="replace")
    user_class = b"".join(packet["options"].get(DHCP_OPT_USER_CLASS, [])).decode(
        "latin-1", errors="replace")
    has_arch = DHCP_OPT_ARCH in packet["options"]
    vendor_l = vendor.lower()
    user_l = user_class.lower()

    etherboot = "etherboot" in vendor_l or "etherboot" in user_l
    patrolbot = "patrolbot" in vendor_l or "patrolbot" in user_l
    pxe_client = (vendor_l.startswith("pxeclient") or "ipxe" in vendor_l
                  or "pxeclient" in user_l or "ipxe" in user_l)
    is_pxe = etherboot or patrolbot or pxe_client or has_arch
    return is_pxe, vendor, user_class, has_arch, etherboot or patrolbot


def _build_proxy_reply(packet: dict, server_ip: str, bootfile: str):
    """Bangun balasan ProxyDHCP OFFER/ACK yang hanya memberi info boot PXE."""
    zero_ip = b"\x00\x00\x00\x00"
    if packet["giaddr"] != zero_ip:
        # DHCP melalui relay diserahkan ke otoritas eksternal.
        return None, None

    if packet["ciaddr"] != zero_ip:
        flags = 0
        destination = (socket.inet_ntoa(packet["ciaddr"]), _UDP_DHCP_CLIENT_PORT)
    else:
        flags = 0x8000  # minta klien menyiarkan balasan
        destination = ("255.255.255.255", _UDP_DHCP_CLIENT_PORT)

    msg_type = DHCP_OFFER if packet["msg_type"] == DHCP_DISCOVER else DHCP_ACK
    server = socket.inet_aton(server_ip)
    file_name = bootfile.encode("latin-1")
    tftp_name = server_ip.encode("latin-1")

    option_values = [
        _dhcp_option(DHCP_OPT_MESSAGE_TYPE, bytes((msg_type,))),
        _dhcp_option(DHCP_OPT_SERVER_IDENTIFIER, server),
        _dhcp_option(DHCP_OPT_VENDOR_CLASS, b"PXEClient"),
        _dhcp_option(DHCP_OPT_TFTP_SERVER, tftp_name),
        _dhcp_option(DHCP_OPT_BOOTFILE, file_name),
        # Enkapsulasi vendor PXE: subopsi 6 (discovery control) = 8 berarti
        # "tanpa menu, gunakan berkas boot di field file".
        _dhcp_option(DHCP_OPT_VENDOR_ENCAP, b"\x06\x01\x08"),
    ]
    guid = packet["options"].get(DHCP_OPT_PXE_GUID, [])
    if guid:
        option_values.append(_dhcp_option(DHCP_OPT_PXE_GUID, guid[0][:17]))
    if DHCP_OPT_ARCH not in packet["options"]:
        # Etherboot 5.4 / Patrolbot-v1 tidak mengirim opsi 93. Memberikan
        # arsitektur BIOS di balasan membuat klien PXE ketat tetap senang.
        option_values.append(_dhcp_option(DHCP_OPT_ARCH, b"\x00\x00"))

    option_data = b"".join(option_values)
    if len(option_data) < 60:
        option_data += bytes(DHCP_OPTION_PAD) * (60 - len(option_data))
    option_data += bytes((DHCP_OPTION_END,))

    header = struct.pack(
        "!BBBB I HH 4s4s4s4s 16s 64s 128s 4s",
        2,  # BOOTREPLY
        packet["htype"],
        packet["hlen"],
        0,
        int.from_bytes(packet["xid"], "big"),
        0,
        flags,
        zero_ip,     # ciaddr: tidak pernah menetapkan alamat
        zero_ip,     # yiaddr: tidak pernah menetapkan alamat
        server,      # siaddr / next-server: sumber TFTP
        zero_ip,     # giaddr
        packet["chaddr"][:16].ljust(16, b"\x00"),
        tftp_name[:63].ljust(64, b"\x00"),
        file_name[:127].ljust(128, b"\x00"),
        DHCP_MAGIC_COOKIE,
    )
    return header + option_data, destination


def _interface_mac(iface: str) -> bytes:
    """Kembalikan alamat MAC antarmuka untuk dipakai sebagai sumber frame."""
    if not iface:
        raise RuntimeError("Antarmuka harus ditentukan untuk penyadapan pasif")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        data = fcntl.ioctl(
            probe.fileno(), _SIOCGIFHWADDR, struct.pack("16s", iface.encode()[:15]))
    return data[18:24]


def _ipv4_checksum(data: bytes) -> int:
    """Hitung checksum header IPv4."""
    if len(data) % 2:
        data += b"\x00"
    total = sum(struct.unpack(f"!{len(data) // 2}H", data))
    while total >> 16:
        total = (total & 0xffff) + (total >> 16)
    return (~total) & 0xffff


def _extract_dhcp_request(frame: bytes):
    """Ambil muatan DHCP/BOOTREQUEST dari frame Ethernet IPv4/UDP yang masuk."""
    if len(frame) < 14 + 20 + 8:
        return None
    ethertype = struct.unpack("!H", frame[12:14])[0]
    offset = 14
    if ethertype == _ETHERTYPE_VLAN:
        if len(frame) < offset + 4:
            return None
        ethertype = struct.unpack("!H", frame[16:18])[0]
        offset += 4
    if ethertype != _ETHERTYPE_IPV4:
        return None

    ip = frame[offset:]
    ihl = (ip[0] & 0x0f) * 4
    if ihl < 20 or len(ip) < ihl + 8 or ip[9] != _IP_PROTO_UDP:
        return None
    if struct.unpack("!H", ip[6:8])[0] & 0x1fff:
        # Fragment tidak dirakit di sini; DHCP biasanya tidak terfragmentasi.
        return None

    udp = ip[ihl:]
    _, dst_port, udp_len, _ = struct.unpack("!HHHH", udp[:8])
    if dst_port != _UDP_DHCP_SERVER_PORT or udp_len < 8 or udp_len > len(udp):
        return None
    return udp[8:udp_len]


def _build_ethernet_frame(dhcp_payload: bytes, dest_ip: str, dest_mac: bytes,
                          src_ip: str, src_mac: bytes, ip_id: int) -> bytes:
    """Bungkus balasan DHCP menjadi frame Ethernet dengan sumber UDP 67."""
    src = socket.inet_aton(src_ip)
    dst = socket.inet_aton(dest_ip)
    udp_len = 8 + len(dhcp_payload)
    udp = struct.pack(
        "!HHHH", _UDP_DHCP_SERVER_PORT, _UDP_DHCP_CLIENT_PORT, udp_len, 0
    ) + dhcp_payload

    total_len = 20 + udp_len
    ip = struct.pack(
        "!BBHHHBBH4s4s", 0x45, 0, total_len, ip_id & 0xffff, 0, 64,
        _IP_PROTO_UDP, 0, src, dst,
    )
    checksum = _ipv4_checksum(ip)
    ip = ip[:10] + struct.pack("!H", checksum) + ip[12:]

    ethernet = (
        dest_mac[:6].ljust(6, b"\x00")
        + src_mac[:6].ljust(6, b"\x00")
        + struct.pack("!H", _ETHERTYPE_IPV4)
    )
    return ethernet + ip + udp


class ProxyDHCPResponder(threading.Thread):
    """Responder ProxyDHCP pasif untuk klien Etherboot/Patrolbot dan PXE.

    Soket UDP 67 sengaja tidak diikat. Paket DHCP disadap lewat AF_PACKET,
    sehingga DISCOVER/REQUEST biasa tetap sampai ke otoritas DHCP eksternal
    (misalnya ICS/NetworkManager). Hanya balasan PXE yang disuntik kembali
    sebagai frame Ethernet dari UDP 67 ke UDP 68. Balasan tidak memuat lease,
    netmask, router, maupun DNS.
    """

    def __init__(self, iface: str, server_ip: str, bootfile: str = PXELINUX_LOADER,
                 log_path: Path = PROXY_DHCP_LOG):
        super().__init__(name="proxy-dhcp", daemon=True)
        self.iface = iface
        self.server_ip = server_ip
        self.bootfile = bootfile
        self.log_path = Path(log_path)
        self.ready = threading.Event()
        self.error: str | None = None
        self._stop = threading.Event()
        self._sock: socket.socket | None = None
        self._ignored_count = 0
        self._last_ignored_log = 0.0

    def _log(self, message: str):
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}"
        try:
            with self.log_path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass
        print(f"[ProxyDHCP] {line}", flush=True)

    def _log_ignored(self, packet: dict, reason: str):
        """Catat paket yang tidak dibalas, dibatasi agar log tidak membanjiri."""
        self._ignored_count += 1
        now = time.monotonic()
        if self._ignored_count > 5 and now - self._last_ignored_log < 30:
            return
        self._last_ignored_log = now
        mac = ":".join(f"{b:02x}" for b in packet["chaddr"][:packet["hlen"]])
        xid = int.from_bytes(packet["xid"], "big")
        self._log(
            f"Paket DHCP non-PXE diabaikan total={self._ignored_count} "
            f"xid=0x{xid:08x} mac={mac} permintaan={packet['msg_type']} "
            f"{reason}; tidak dibalas - otoritas DHCP eksternal tetap menangani lease"
        )

    def stop(self):
        self._stop.set()
        sock = self._sock
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass
        if self.is_alive() and threading.current_thread() is not self:
            self.join(timeout=2)

    def run(self):
        sock = None
        try:
            if not hasattr(socket, "AF_PACKET"):
                raise RuntimeError("AF_PACKET tidak tersedia pada sistem ini")
            server_mac = _interface_mac(self.iface)
            # ETH_P_ALL diperlukan agar frame VLAN (ethertype 0x8100) juga
            # sampai ke sini; _extract_dhcp_request() yang menyaring IPv4.
            sock = socket.socket(
                socket.AF_PACKET, socket.SOCK_RAW, socket.htons(_ETH_P_ALL))
            sock.bind((self.iface, 0))
            self._sock = sock
            self.ready.set()
            self._log(
                f"mendengarkan secara pasif pada {self.iface} (UDP 67 tidak diikat), "
                f"nama berkas boot: {self.bootfile}, server berikutnya: {self.server_ip} "
                "- paket DHCP biasa tetap diteruskan ke otoritas eksternal tanpa dibalas"
            )
        except Exception as e:
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass
            self.error = str(e)
            self.ready.set()
            self._log(
                f"tidak dapat memulai penyadapan ProxyDHCP pada "
                f"{self.iface or 'semua antarmuka'}: {e}"
            )
            return

        try:
            while not self._stop.is_set():
                try:
                    readable, _, _ = select.select([sock], [], [], 0.5)
                except (OSError, ValueError):
                    break
                if not readable:
                    continue
                try:
                    frame, addr = sock.recvfrom(65535)
                except BlockingIOError:
                    continue
                except OSError:
                    break
                if len(addr) >= 3 and addr[2] == _PACKET_OUTGOING:
                    continue

                data = _extract_dhcp_request(frame)
                if data is None:
                    continue
                packet = _parse_dhcp_packet(data)
                if packet is None:
                    continue
                if packet["msg_type"] not in (DHCP_DISCOVER, DHCP_REQUEST, DHCP_INFORM):
                    self._log_ignored(packet, f"jenis pesan {packet['msg_type']}")
                    continue

                is_pxe, vendor, user_class, has_arch, legacy = _describe_dhcp_request(packet)
                if not is_pxe:
                    self._log_ignored(
                        packet,
                        f"kelas-vendor={vendor!r} kelas-pengguna={user_class!r}",
                    )
                    continue

                reply, destination = _build_proxy_reply(packet, self.server_ip, self.bootfile)
                if reply is None:
                    continue

                dest_ip = destination[0]
                if dest_ip == "255.255.255.255" or packet["htype"] != 1:
                    dest_mac = b"\xff" * 6
                else:
                    dest_mac = packet["chaddr"][:6]
                reply_frame = _build_ethernet_frame(
                    reply, dest_ip, dest_mac, self.server_ip, server_mac,
                    int.from_bytes(packet["xid"][:2], "big"),
                )
                try:
                    sock.send(reply_frame)
                except OSError as e:
                    self._log(f"gagal mengirim balasan PXE ke {destination}: {e}")
                    continue

                xid = int.from_bytes(packet["xid"], "big")
                mac = ":".join(f"{b:02x}" for b in packet["chaddr"][:packet["hlen"]])
                arch = int.from_bytes(packet["options"][DHCP_OPT_ARCH][0], "big") \
                    if has_arch and packet["options"].get(DHCP_OPT_ARCH) else None
                arch_text = f"{arch}" if arch is not None else "TIDAK_ADA"
                self._log(
                    f"Balasan PXE (sadap pasif) xid=0x{xid:08x} klien={mac} "
                    f"permintaan={packet['msg_type']} kelas-vendor={vendor!r} "
                    f"kelas-pengguna={user_class!r} opsi93={arch_text}"
                    f"{' (Etherboot/Patrolbot)' if legacy else ''}; "
                    f"nama berkas boot: {self.bootfile}, server berikutnya: {self.server_ip}"
                )
        finally:
            try:
                sock.close()
            except Exception:
                pass
            self._sock = None
            self._log("dihentikan")


def start_proxy_dhcp(iface: str, server_ip: str, bootfile: str = PXELINUX_LOADER):
    """Mulai responder ProxyDHCP dalam proyek; mengembalikan utasnya."""
    stop_proxy_dhcp()
    responder = ProxyDHCPResponder(iface, server_ip, bootfile)
    state.proxy_dhcp = responder
    responder.start()
    responder.ready.wait(timeout=3)
    if responder.error:
        warn(f"Responder ProxyDHCP gagal dimulai: {responder.error}")
    return responder


def stop_proxy_dhcp():
    """Hentikan hanya responder ProxyDHCP milik skrip ini."""
    responder = state.proxy_dhcp
    state.proxy_dhcp = None
    if responder is not None:
        responder.stop()
