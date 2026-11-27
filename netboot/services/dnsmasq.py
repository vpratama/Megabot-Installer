"""Siklus hidup proses dnsmasq dan operasi status/pembersihan lingkup proyek."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from ..model.assets import discover_iso_files
from ..model.constants import (
    DEFAULT_DNSMASQ_CONF,
    DEFAULT_DNSMASQ_LOG,
    DEFAULT_DNSMASQ_PID,
    DEFAULT_SERVER_OUTPUT_LOG,
    DNSMASQ_DIR_ABS,
    ISO_DIR,
    PROXY_DHCP_LOG,
    TFTP_ASSETS,
)
from ..presenter.lifecycle import install_signal_handlers
from .proxy_dhcp import stop_proxy_dhcp
from ..model.state import state
from ..model.utils import filesystem_ids, script_dir
from ..view.console import err, log, run, warn

def _is_dnsmasq_cmdline(cmdline: str) -> bool:
    """Benar jika cmdline /proc milik proses dnsmasq (bukan skrip Python ini)."""
    if not cmdline:
        return False
    # cmdline dipisah NUL. Periksa SETIAP token: menangkap keduanya
    #   /usr/sbin/dnsmasq -C ...                (biner asli)
    #   /bin/sh ./dnsmasq/dnsmasq -k ...        (biner proyek)
    # cmdline python kita: python3 netboot.py --dnsmasq-bin ...
    # tidak ada token yang basenya persis dnsmasq/dnsmasqs, jadi aman.
    tokens = cmdline.split("\x00") if "\x00" in cmdline else cmdline.split()
    for tok in tokens:
        if not tok:
            continue
        # buang flag gaya --dnsmasq-bin=... - basenya menjadi --dnsmasq-bin=...
        # sehingga hanya basename persis yang dihitung
        if Path(tok).name in ("dnsmasq", "dnsmasqs"):
            return True
    return False

def get_dnsmasq_pids():
    """Semua PID dnsmasq yang berjalan, kecuali proses python ini."""
    pids = set()
    me = os.getpid()
    # Cara utama: pindai /proc (tidak mencocokkan cmdline python kita sendiri)
    try:
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            if pid == me:
                continue
            try:
                cmdline = (entry / "cmdline").read_bytes().decode(errors="ignore")
                if _is_dnsmasq_cmdline(cmdline):
                    pids.add(pid)
            except Exception:
                continue
    except Exception:
        pass
    # Cadangan: pgrep -x (nama proses persis, aman)
    try:
        out = subprocess.run(["pgrep", "-x", "dnsmasq"], capture_output=True, text=True, timeout=3)
        for line in out.stdout.splitlines():
            line = line.strip()
            if line.isdigit() and int(line) != me:
                pids.add(int(line))
    except Exception:
        pass
    # Berkas PID (b bisa basi, sertakan hanya jika pid itu benar-benar dnsmasq)
    try:
        pid_file = DEFAULT_DNSMASQ_PID
        if pid_file.exists():
            pid = int(pid_file.read_text().strip())
            if pid != me and pid in pids:
                pids.add(pid)
            elif pid != me:
                # Verifikasi lewat /proc sebelum mempercayai berkas pid
                try:
                    cmdline = (Path(f"/proc/{pid}/cmdline")).read_bytes().decode(errors="ignore")
                    if _is_dnsmasq_cmdline(cmdline):
                        pids.add(pid)
                except Exception:
                    pass
    except Exception:
        pass
    return sorted(pids)

def _kill_pid(pid: int, timeout: float = 3.0):
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return True
    except PermissionError:
        # Coba lewat perintah kill (mungkin butuh root)
        subprocess.run(["kill", str(pid)], check=False)
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.2)
    try:
        os.kill(pid, signal.SIGKILL)
    except Exception:
        subprocess.run(["kill", "-9", str(pid)], check=False)
    time.sleep(0.3)
    try:
        os.kill(pid, 0)
        return False
    except ProcessLookupError:
        return True

def kill_all_dnsmasq(verbose: bool = True):
    """Hentikan hanya instansi dnsmasq yang dimulai proyek ini.

    Otoritas DHCP eksternal (Internet Connection Sharing / router /
    dnsmasq NetworkManager) harus tetap berjalan. Kami mengenali instansi
    sendiri lewat jalur konfigurasi proyek di cmdline, bukan hanya nama proses.
    """
    conf = str(state.conf_path or DEFAULT_DNSMASQ_CONF)
    conf_name = Path(conf).name
    if verbose:
        log(f"Menghentikan dnsmasq proyek ini ({conf_name}) - DHCP eksternal tidak disentuh...")

    # Anak proses di latar depan kita, jika ada.
    child = state.child_proc
    if child is not None and child.poll() is None:
        try:
            child.terminate()
            try:
                child.wait(timeout=3)
            except Exception:
                child.kill()
        except Exception:
            pass

    pids: set[int] = set()
    try:
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            if pid == os.getpid():
                continue
            try:
                cmdline = (entry / "cmdline").read_bytes().decode(errors="ignore")
            except Exception:
                continue
            if not _is_dnsmasq_cmdline(cmdline):
                continue
            if conf in cmdline or conf_name in cmdline:
                pids.add(pid)
    except Exception:
        pass

    # Cadangan berkas PID, hanya jika benar-benar konfigurasi kita.
    pid_file = DEFAULT_DNSMASQ_PID
    try:
        if pid_file.exists():
            pid = int(pid_file.read_text().strip())
            cmdline = (Path(f"/proc/{pid}/cmdline")).read_bytes().decode(errors="ignore")
            if _is_dnsmasq_cmdline(cmdline) and (conf in cmdline or conf_name in cmdline):
                pids.add(pid)
    except Exception:
        pass

    for pid in sorted(pids):
        _kill_pid(pid, timeout=2.0)
    # SIGKILL hanya untuk sisa-sisa milik kita sendiri.
    for pid in sorted(pids):
        try:
            os.kill(pid, 0)
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    try:
        if pid_file.exists():
            pid_file.unlink()
    except Exception:
        pass

    remaining = []
    for pid in sorted(pids):
        try:
            os.kill(pid, 0)
            remaining.append(pid)
        except ProcessLookupError:
            pass
    if verbose:
        if remaining:
            warn(f"Tidak dapat menghentikan PID dnsmasq proyek: {remaining}")
        else:
            log("dnsmasq proyek dihentikan. Otoritas DHCP eksternal tetap berjalan.")
    return not remaining
def _fix_tftp_file(path: Path, uid: int, gid: int, mode: int = 0o644):
    if path.is_symlink() or not (path.is_file() or path.is_dir()):
        return
    try:
        if os.geteuid() == 0:
            os.chown(path, uid, gid)
        path.chmod(mode)
    except Exception as e:
        warn(f"Tidak dapat menyiapkan {path}: {e}")

def prepare_local_tftp_root(tftp_root: Path):
    """Buat akar TFTP proyek dan siapkan hanya aset boot yang dikenal.

    Sengaja tidak melakukan chown/chmod rekursif ke seluruh proyek: .git dan
    berkas pengguna lain harus tetap tidak tersentuh. Berkas yang dibuat
    sudo/root dikembalikan ke pemilik proyek agar tftp-secure dnsmasq menerimanya.
    ISO yang ditemukan di folder isos/ ikut disiapkan satu per satu.
    """
    tftp_root.mkdir(parents=True, exist_ok=True)
    uid, gid = filesystem_ids(tftp_root)
    for name in TFTP_ASSETS:
        _fix_tftp_file(tftp_root / name, uid, gid, 0o644)
    for iso in discover_iso_files(tftp_root):
        _fix_tftp_file(iso, uid, gid, 0o644)
    pxelinux_cfg = tftp_root / "pxelinux.cfg"
    if pxelinux_cfg.is_dir():
        _fix_tftp_file(pxelinux_cfg, uid, gid, 0o755)


def resolve_dnsmasq_bin(explicit: str | None = None):
    """Cari biner dnsmasq. Prioritas: --dnsmasq-bin > biner sistem > dnsmasq/ proyek > PATH.

    Pemeriksaan proyek mencakup tata letak berikut:
      dnsmasq/dnsmasq              (biner di direktori runtime proyek)
      dnsmasq/dnsmasqs/dnsmasq     (folder bernama dnsmasqs berisi biner)
      dnsmasq/bin/dnsmasq, dnsmasq/sbin/dnsmasq
    Mengembalikan (string_jalur_biner, bool_apakah_lokal)
    """
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    # Biner dnsmasq/dnsmasq bawaan bisa melaporkan "unknown interface" untuk
    # beberapa nama antarmuka saat dijalankan dengan sudo. Utamakan biner OS yang dipakai
    # NetworkManager di host ini; mendukung konfigurasi lokal proyek dan akar TFTP yang sama.
    sd = script_dir()
    system_bin = Path("/usr/bin/dnsmasq")
    if system_bin.is_file():
        candidates.append(system_bin)
    candidates += [
        DNSMASQ_DIR_ABS / "dnsmasq",
        DNSMASQ_DIR_ABS / "dnsmasqs",
        DNSMASQ_DIR_ABS / "dnsmasq.exe",
        DNSMASQ_DIR_ABS / "dnsmasqs" / "dnsmasq",
        DNSMASQ_DIR_ABS / "dnsmasqs" / "dnsmasqs",
        DNSMASQ_DIR_ABS / "bin" / "dnsmasq",
        DNSMASQ_DIR_ABS / "sbin" / "dnsmasq",
    ]
    for c in candidates:
        if c.is_file():
            # Pastikan bit eksekusi di unix
            try:
                if os.name != "nt" and not os.access(c, os.X_OK):
                    os.chmod(c, 0o755)
            except Exception:
                pass
            is_local = sd in c.parents or c.parent == sd
            log(f"Memakai biner dnsmasq: {c} (lokal={is_local})")
            return str(c), is_local
    which = shutil.which("dnsmasq")
    if which:
        log(f"Memakai dnsmasq sistem: {which}")
        return which, False
    warn("Tidak ada biner dnsmasq ditemukan di direktori skrip atau PATH - akan mencoba 'dnsmasq' dari PATH dan instalasi apt mungkin memperbaikinya")
    return "dnsmasq", False
def stop_local_dnsmasq(conf_path: Path | None = None):
    # Dipertahankan untuk kompatibilitas - hanya menghentikan dnsmasq proyek ini.
    # Lihat kill_all_dnsmasq() untuk logika lengkapnya.
    return kill_all_dnsmasq(verbose=True)
def configure_dnsmasq_service(dnsmasq_bin: str = "dnsmasq", is_local: bool = False, conf_path: Path | None = None):
    """Dipertahankan untuk kompatibilitas - kini menjalankan dnsmasq di LATAR DEPAN (memblokir).

    Skrip ini BUKAN layanan latar: tidak ada systemctl enable/start/restart,
    tidak ada pembuatan daemon. Fungsi ini memblokir sampai dnsmasq keluar / Ctrl+C.
    Saat keluar / kegagalan, hanya menghentikan anak dnsmasq proyek ini dan ProxyDHCP.
    """
    return run_dnsmasq_foreground(dnsmasq_bin, conf_path)
def run_dnsmasq_foreground(dnsmasq_bin: str = "dnsmasq", conf_path: Path | None = None):
    """Jalankan dnsmasq di latar depan, memblokir. Mengembalikan kode keluar.

    - Hentikan hanya dnsmasq proyek ini lebih dulu (DHCP eksternal tidak disentuh)
    - Jalankan: <bin> -C <conf> -k --pid-file=./dnsmasq/dnsmasq.pid --log-facility=./dnsmasq/dnsmasq.log
      -k / --keep-in-foreground = JANGAN menjadikan daemon
    - ProxyDHCP adalah utas dalam proses, dihentikan di blok finally bawah
    - Ctrl+C / SIGTERM / kegagalan -> hentikan hanya layanan kita (DHCP eksternal tetap hidup)
    """
    if conf_path is None:
        conf_path = DEFAULT_DNSMASQ_CONF
    state.conf_path = conf_path
    state.cleanup_done = False
    install_signal_handlers()
    # (1) Hentikan yang sudah ada sebelum memulai yang baru
    kill_all_dnsmasq(verbose=True)
    # Uji konfigurasi lebih dulu
    log(f"Menguji konfigurasi: {dnsmasq_bin} -C {conf_path} --test")
    r = subprocess.run([dnsmasq_bin, "-C", str(conf_path), "--test"], capture_output=True, text=True)
    print(r.stdout)
    print(r.stderr)
    if r.returncode != 0:
        err(f"dnsmasq --test gagal untuk {conf_path}")
        kill_all_dnsmasq(verbose=False)
        sys.exit(1)
    pid_file = DEFAULT_DNSMASQ_PID
    log_file = DEFAULT_DNSMASQ_LOG
    try:
        log_file.parent.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    cmd = [dnsmasq_bin, "-C", str(conf_path), "-k", f"--pid-file={pid_file}", f"--log-facility={log_file}"]
    log(f"Memulai dnsmasq di LATAR DEPAN (skrip ini tetap berjalan, Ctrl+C untuk berhenti):")
    log(f"  $ {' '.join(cmd)}")
    log("  -> Tidak ada layanan latar yang tertinggal. Menghentikan skrip ini hanya membunuh dnsmasq + ProxyDHCP kita.")
    print("")
    print("=" * 70)
    print("MODE LATAR DEPAN - dnsmasq berjalan. Tekan Ctrl+C untuk menghentikannya.")
    print(f"Log: {log_file}  |  Berkas pid: {pid_file}  |  Konf: {conf_path}")
    print("=" * 70)
    print("", flush=True)
    proc = None
    try:
        proc = subprocess.Popen(cmd, start_new_session=True)
        state.child_proc = proc
        try:
            pid_file.write_text(str(proc.pid))
        except Exception:
            pass
        rc = proc.wait()
        log(f"Proses dnsmasq di latar depan keluar dengan kode {rc}")
        return rc
    except KeyboardInterrupt:
        print("\n[!] Ctrl+C - menghentikan dnsmasq...", flush=True)
        return 130
    except Exception as e:
        err(f"dnsmasq di latar depan mengalami kegagalan: {e}")
        return 1
    finally:
        stop_proxy_dhcp()
        state.child_proc = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except Exception:
                    proc.kill()
            except Exception:
                pass
        kill_all_dnsmasq(verbose=True)
        log("dnsmasq di latar depan dihentikan. Tidak ada layanan latar yang tertinggal.")
def show_status(tftp_root: Path, conf_path: Path, dnsmasq_bin: str = "dnsmasq", is_local: bool = False):
    print("\n=== STATUS (hanya baca, TIDAK menghentikan apa pun) ===")
    print(f"Direktori skrip: {script_dir()}")
    print(f"Biner dnsmasq: {dnsmasq_bin} (lokal={is_local})")
    print(f"PID dnsmasq berjalan: {get_dnsmasq_pids() or 'tidak ada'}")
    print(f"Akar TFTP (lokal proyek): {tftp_root}")
    print("\nAset boot:")
    for name in TFTP_ASSETS:
        f = tftp_root / name
        if f.is_file():
            print(f"  {f} ({f.stat().st_size} bita)")
    print(f"\nKonf dnsmasq: {conf_path} ada={conf_path.exists()}")
    if conf_path.exists():
        print(conf_path.read_text())
    pid_file = DEFAULT_DNSMASQ_PID
    log_file = DEFAULT_DNSMASQ_LOG
    print(f"\n--- dnsmasq di latar depan ---")
    print(f"berkas pid: {pid_file} ada={pid_file.exists()}")
    if pid_file.exists():
        print(f"pid: {pid_file.read_text().strip()}")
    print(f"berkas log: {log_file} ada={log_file.exists()}")
    if log_file.exists():
        print(log_file.read_text()[-2000:])
    print("\n--- port mendengar (ProxyDHCP adalah utas Python di 67/udp; dnsmasq melayani 69/udp TFTP) ---")
    run(["ss", "-tulpn"], check=False)
    print("\nCatatan: skrip ini hanya berjalan di latar depan. Jika tidak ada pid dnsmasq yang tercantum,")
    print("server TIDAK berjalan. Mulai ulang - akan menghentikan sisa proyek terlebih dahulu.")
def do_cleanup(tftp_root: Path, conf_path: Path, dnsmasq_bin: str = "dnsmasq", is_local: bool = False):
    """Hentikan layanan proyek ini dan hapus berkas runtime, dengan aset boot tetap disimpan."""
    log("Membersihkan - menghentikan dnsmasq proyek + ProxyDHCP terlebih dahulu...")
    stop_proxy_dhcp()
    kill_all_dnsmasq(verbose=True)
    if conf_path.exists():
        conf_path.unlink()
        log(f"Menghapus {conf_path}")
    for p in (DEFAULT_DNSMASQ_PID, DEFAULT_DNSMASQ_LOG, PROXY_DHCP_LOG, DEFAULT_SERVER_OUTPUT_LOG):
        if p.exists():
            p.unlink()
            log(f"Menghapus {p}")
    log(f"Aset boot tetap disimpan di {tftp_root}")
    # Tidak ada restart systemctl - skrip hanya berjalan di latar depan, tidak boleh ada yang tersisa.
    # Sapuan akhir untuk membuktikan tidak ada yang selamat dari pembersihan.
    kill_all_dnsmasq(verbose=True)
    log("Pembersihan selesai. Tidak ada layanan proyek yang tersisa. Otoritas DHCP eksternal tidak disentuh.")
