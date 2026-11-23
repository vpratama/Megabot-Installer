# Megabot Installer

<p align="center">
  <img src="https://github.com/vpratama/Peoplebot-Megabot-OS-Installer-Tools/blob/main/logo.bmp?raw=true" alt="Peoplebot-Megabot"/>
</p>

## Ringkasan

Proyek ini menyediakan infrastruktur lengkap **TFTP/PXE boot** untuk instalasi dan recovery sistem Peoplebot dan Megabot melalui jaringan. Mendukung semua jenis firmware:

- **Legacy BIOS** — melalui syslinux/pxelinux
- **UEFI BIOS** — melalui iPXE UEFI
- **UEFI Secure Boot** — melalui shim + iPXE

Skrip `isolisting.py` secara otomatis memindai folder `isos/`, menghasilkan menu boot, menjalankan server DHCP/TFTP/HTTP, dan mengunduh file boot yang diperlukan jika belum ada.

### Menu Boot yang Dihasilkan

Setiap file ISO menghasilkan **dua pilihan boot**:

1. **Boot from Local Hard Drive** — entri paling atas untuk boot ke sistem yang sudah terpasang
2. **Streaming ISO Boot** — ISO di-loop-mount di host dan diekspor via NFS (default)
3. **ISO Load to RAM (Memdisk)** — ISO dimuat penuh ke RAM client

> Entri **Direct ISO Boot**, **Extracted ISO Boot**, dan **Netboot Online** sudah dihapus dari menu.

Contoh menu Legacy BIOS (`boot/pxelinux.cfg/default`):

```text
LABEL local                          -> Boot from Local Hard Drive
LABEL streaming_iso_0                -> <iso-1> - Streaming ISO Boot
LABEL ramdisk_iso_0                  -> <iso-1> - ISO Load to RAM (Memdisk)
LABEL streaming_iso_1                -> <iso-2> - Streaming ISO Boot
LABEL ramdisk_iso_1                  -> <iso-2> - ISO Load to RAM (Memdisk)
DEFAULT streaming_iso_0
```

Menu UEFI (`boot/uefi_menu.txt`) menghasilkan entri yang sama dengan format iPXE (`item --key`).

### Input keyboard/mouse di VirtualBox

Agar mouse tidak macet di desktop live, VM sebaiknya memakai:

```bash
VBoxManage modifyvm "Peoplebot Emulation" --usb-ehci=on --mouse=usbtablet --keyboard=ps2
```

Ini memberi **USB tablet** (pointer absolut) untuk mouse dan tetap memakai **PS/2 keyboard**. Initrd yang disajikan juga memuat modul input `psmouse`, `usbhid`, `hid_generic`, `usbcore`, `ehci_hcd`, dan `xhci_hcd`, sehingga keyboard/mouse PS/2 maupun USB keduanya dikenali oleh guest. Driver jaringan untuk komputer nyata juga dimuat lebih awal (Intel `e100`/`e1000`/`e1000e`/`igb`/`igc`/`ixgbe`/`i40e`/`ice`, Realtek `r8169`/`8139too`, Atheros `alx`/`atl1*`, Broadcom `tg3`/`bnx2`/`bnx2x`/`b44`, Marvell `skge`/`sky2`, VIA/SiS/NVIDIA `via-rhine`/`sis900`/`forcedeth`, serta `virtio_net`/`vmxnet3`) supaya DHCP di guest tidak gagal hanya karena modul NIC belum termuat.

### Recovery dari Debian netinstall bersih (post-install only)

Hanya ada satu skrip post-install: `setup-peoplebot-guest.sh`. Skrip ini **hanya dijalankan setelah** netinstall Debian selesai dan login berhasil. Skrip tidak menginstal Debian dan tidak membuat media boot.

Dari guest yang baru terinstal, jalankan langsung dari server PXE:

```bash
curl -fsSL http://192.168.1.110:8085/setup-peoplebot-guest.sh | sudo bash
```

`isolisting.py` menyajikan skrip tersebut beserta payload dan manifest recovery melalui HTTP, sehingga tidak perlu menyalin bundle ke guest. Opsi bisa ditambahkan setelah `bash`, misalnya:

```bash
curl -fsSL http://192.168.1.110:8085/setup-peoplebot-guest.sh |
  sudo bash -s -- --iface enp0s3 --ip 192.168.1.108 --password peoplebot
```

Jika dijalankan dari bundle lokal, skrip otomatis memakai **seluruh folder `recovery/`** di bundle sebagai sumber (tidak perlu HTTP):

```bash
sudo ./install.sh --iface enp0s3 --ip 192.168.1.108 --password peoplebot
# atau langsung:
sudo ./scripts/setup-peoplebot-guest.sh --recovery-dir /path/ke/recovery
```

`install.sh` meneruskan semua opsi ke `scripts/setup-peoplebot-guest.sh`. Opsi lain: `--base-url` untuk server lain, `--payload`/`--packages`/`--services` untuk override file tertentu, dan `--files-only` untuk memulihkan **hanya berkas** dari `recovery/` tanpa apt/jaringan/layanan (bisa dipakai di host non-Debian, misalnya CachyOS/Arch). Skrip bisa dijalankan berulang (idempotent) dan menerima `--skip-apt`, `--skip-repos`, `--no-upgrade`, `--skip-network`, serta `--no-start` untuk pemulihan bertahap.

Saat `--recovery-dir` dipakai, semua manifest dibaca, **semua arsip** di `recovery/payload/` (`*.tar`, `*.tar.gz`, `*.tgz`, `*.tar.xz`, `*.tar.bz2`) dipulihkan satu per satu, dan seluruh pohon `recovery/` juga disalin ke guest di `/var/lib/peoplebot/recovery` agar tidak ada data recovery yang tertinggal.

Sebelum menginstal paket, skrip secara otomatis:

1. Menambahkan repository Debian 12 (bookworm) lengkap: `main`, `contrib`, `non-free`, `non-free-firmware`, `bookworm-updates`, `bookworm-security`, dan `bookworm-backports`, serta repository external yang kompatibel dengan Debian:
   - **ROS** (`packages.ros.org/ros2/ubuntu bookworm main`) — satu-satunya endpoint yang menyediakan suite `bookworm` (dengan dukungan i386; file `Release`-nya berlabel "ROS bookworm Debian Repository"). Endpoint `/ros/ubuntu` **tidak dipakai** karena tidak punya suite `bookworm` (404). Key diunduh dari `raw.githubusercontent.com/ros/rosdistro/master/ros.asc`; `ros2.key` tidak tersedia dan `packages.ros.org/ros.key` bermasalah dengan SSL.
   - **Caddy** (`dl.cloudsmith.io/public/caddy/stable`) — endpoint resmi Cloudsmith; `pkg.cloudsmith.io` tidak bisa di-resolve. Repo ini tidak punya biner i386, tetapi `caddy` tersedia di Debian bookworm `main` (v2.6.2), jadi tetap terinstal pada guest i386.
   - **Clonezilla** — tidak ada repo apt di `clonezilla.org/clonezilla-live/apt` (index dan key 404), jadi tidak ditambahkan. `clonezilla` diinstal dari Debian bookworm `main` (v5.3.17, `Architecture: all`).
   - **Rescuezilla (repo lokal khusus)** — repo apt tidak tersedia, tetapi rilis GitHub menyediakan `.deb` resmi `rescuezilla_2.6.2-1_all.deb`. Skrip mengunduhnya, membuat indeks `Packages`/`Packages.gz`, dan mendaftarkan `deb [trusted=yes] file:/var/cache/peoplebot-local-repo ./`. Karena bukan repo remote, tidak perlu kunci GPG. Semua dependensinya tersedia di bookworm i386. Bisa dinonaktifkan dengan `GUEST_RESCUEZILLA_REPO=false` atau URL diganti lewat `GUEST_RESCUEZILLA_DEB_URL`.
2. Mengunduh kunci repo dengan retry (curl/wget, beberapa URL fallback).
3. Memverifikasi index repo (`Release`/`InRelease`/`Packages.gz`) sebelum menambahkannya. Repo yang tidak dapat diakses **tidak ditambahkan**, supaya tidak menggagalkan `apt-get update`.
4. Menjalankan `apt-get update` (diulang hingga 3 kali; jika masih gagal, semua repo eksternal dinonaktifkan otomatis dan update diulang).
5. Menjalankan `apt-get dist-upgrade` (fallback ke `apt-get upgrade`, dapat dinonaktifkan dengan `--no-upgrade`).
6. Baru menginstal **semua** paket dari manifest (307 paket) tanpa melewati satu pun. Instalasi massal dicoba lebih dulu; jika ada konflik, skrip memperbaiki paket setengah terkonfigurasi lalu menginstal satu per satu, dan terakhir memverifikasi bahwa setiap paket berstatus `install ok installed`.

File `/etc/apt/sources.list` lama dibackup ke `/etc/apt/sources.list.peoplebot-bak`. Jika repo eksternal dinonaktifkan otomatis, filenya diberi akhiran `.disabled`.

Guest dipulihkan secara eksak dari:

- `recovery/manifests/guest-packages.txt` — daftar **semua** paket Debian yang terpasang (307 paket)
- `recovery/manifests/guest-enabled-services.txt` — daftar **semua** 55 unit systemd yang diaktifkan (service, socket, timer, target). Skrip mengaktifkan semuanya, bukan hanya daftar bawaan.
- `recovery/payload/guest-payload.tar.gz` — **semua** isi payload (8328 file) dipulihkan apa adanya: semua path level atas yang ada (`etc`, `home`, `opt`, `srv`, `usr`, `var`), file/direktori tersembunyi, symlink (termasuk yang rusak), dan semua direktori home. `home/peoplebot` otomatis dipetakan ke `GUEST_USER` jika nama user diganti. Isinya mencakup konfigurasi, skrip `/usr/local/bin`, layanan systemd, desktop LXDE, web root, dan file PXE guest.
- Seluruh isi folder `recovery/` (termasuk `README.md`, manifest tambahan, dan arsip payload lain di masa depan) ikut dipulihkan ke `/var/lib/peoplebot/recovery` saat dijalankan dari bundle lokal.

Guest asli adalah **Debian 12 i386**. Skrip akan menolak arsitektur lain kecuali `--force-arch` diberikan (kecuali `--files-only`, yang memang hanya memulihkan berkas). File besar `/srv/megabot-pxe/payload/megabot-full.squashfs` sengaja tidak disertakan dalam payload; ambil dari ISO/backup terpisah jika diperlukan.

Pastikan file ISO tersedia di `isos/` agar menu boot dapat dibuat.

### Menjalankan bersama iVentoy

Proyek ini dan iVentoy sama-sama memakai UDP/69 untuk DHCP/TFTP, jadi hanya satu yang bisa aktif pada satu waktu. Keduanya sudah dikonfigurasi penuh dan bisa dipakai bergantian lewat:

```bash
sudo /home/luminaire/switch-pxe.sh iventoy      # pakai iVentoy
sudo /home/luminaire/switch-pxe.sh standalone   # pakai proyek ini
sudo /home/luminaire/switch-pxe.sh status
```

Mode `standalone` berjalan di foreground (Ctrl+C untuk menghentikan semua layanan).

---

## Struktur Folder

```
├── isolisting.py           # Generator menu + server PXE/TFTP/HTTP + endpoint recovery
├── install.sh              # Launcher lokal untuk setup-peoplebot-guest.sh
├── .env                    # Konfigurasi aktif (nilai nyata)
├── .env.example            # Template konfigurasi (semua nilai placeholder)
├── .gitignore              # Daftar file/folder yang diabaikan git
│
├── isos/                   # File ISO untuk PXE boot (ROOT project)
│   ├── .gitkeep                              # Menjaga folder tetap ada di git
│   ├── debian-12-i386-netinst-mini.iso        # Installer Debian 12 i386
│   └── clonezilla-live-3.2.0-5-i686-pae.iso   # Clone/restore image
│
├── boot/                   # TFTP root - semua file boot PXE
│   ├── dnsmasq             # Binary dnsmasq (bundled)
│   ├── pxelinux.0          # Bootloader Legacy BIOS
│   ├── ldlinux.c32
│   ├── libutil.c32
│   ├── menu.c32
│   ├── memdisk             # RAM disk untuk boot ISO ke memori
│   ├── ipxe.pxe, undionly.kpxe
│   ├── ipxe.efi, shimx64.efi, mmx64.efi, grubx64.efi
│   ├── index.html, logo.bmp
│   ├── uefi_menu.txt       # Menu UEFI (dihasilkan otomatis, diabaikan git)
│   ├── pxelinux.cfg/
│   │   └── default         # Menu boot Legacy BIOS (dihasilkan otomatis, diabaikan git)
│   ├── iso-mounted/        # Mount loop ISO (dihasilkan otomatis, diabaikan git)
│   ├── extracted/          # Hasil ekstraksi fallback (dihasilkan otomatis)
│   ├── patched/            # Initrd hasil patch (dihasilkan otomatis)
│   └── tinycore-lists/     # Daftar ekstensi Tiny Core (dihasilkan otomatis)
│
├── scripts/
│   └── setup-peoplebot-guest.sh   # SATU-SATUNYA skrip post-install
│
└── recovery/
    ├── README.md
    ├── manifests/          # Daftar paket & layanan guest
    └── payload/
        └── guest-payload.tar.gz
```

Endpoint HTTP yang disajikan `isolisting.py`:

- `/setup-peoplebot-guest.sh` — skrip post-install untuk `curl | bash`
- `/recovery/payload/guest-payload.tar.gz`
- `/recovery/manifests/guest-packages.txt`
- `/recovery/manifests/guest-enabled-services.txt`
- `/isos/<nama>.iso` — dibaca langsung dari folder `isos/` di root proyek (tidak ada folder `isos` di dalam `boot/`)

### File yang Diabaikan Git (`.gitignore`)

- `boot/pxelinux.cfg/` — menu Legacy BIOS hasil generate
- `boot/iso-mounted/` — hasil mount loop ISO
- `boot/uefi_menu.txt` — menu UEFI hasil generate
- `isos/*` — semua file di dalam `isos/` (dengan pengecualian `isos/.gitkeep` agar folder tetap ada)

---

## Cara Kerja

### 1. Deteksi ISO & Menu Boot

`isolisting.py` membaca semua file `.iso` di folder `isos/` lalu menentukan metode boot:

| Ukuran ISO | Metode Boot | Keterangan |
|------------|-------------|------------|
| ≤ `PXE_MAX_MEMDISK_MB` | **Memdisk** | ISO dimuat penuh ke RAM |
| > `PXE_MAX_MEMDISK_MB` | **Streaming ISO** | ISO di-loop-mount di host, diekspor via NFS; client baca blok sesuai kebutuhan |

Secara default (`PXE_ISO_STREAM_MODE="loop_nfs"`) setiap ISO **tidak diekstrak** lagi. Host melakukan `mount -o loop,ro,isos/<nama>.iso iso-mounted/<nama>/`, lalu direktori mount tersebut diekspor read-only lewat NFS. Kernel/initrd dimuat dari mount yang sama via TFTP/HTTP, dan root live client memakai:

```text
initrd=... boot=live ... netboot=nfs nfsroot=<server>:/path/iso-mounted/<iso> \
  nfsopts=nfsvers=3 overlay-size=20% ramdisk-size=10% nopersistence noswap
```

Ini adalah streaming penuh di sisi host: tidak ada salinan ISO besar, tidak ada `fetch=` yang memasukkan squashfs 300–500 MB ke ramfs client, dan client 32-bit dengan RAM 448 MB hanya membaca berkas yang benar-benar dipakai. NFSv3 dipaksa agar export runtime tidak gagal dengan **"mount point does not exist"**. Jangan menambahkan `,tcp`: initrd Clonezilla i686 tidak selalu membawa dukungan NFS-over-TCP dan akan gagal dengan **"NFS over TCP not available"**. Default memakai UDP.

ISO megabot juga memiliki kekurangan pada `filesystem.squashfs`: tidak ada `/dev`, `/run`, `/sys`, `/proc`, dan `/tmp`. Tanpa perbaikan, initramfs gagal pada `mount: /root/dev: mount point does not exist` sebelum masuk ke desktop. Skrip menyisipkan overlay cpio kecil ke initrd yang disajikan (`patched/<iso>/initrd.img`) untuk membuat direktori tersebut tepat sebelum `switch_root`. Ini tidak mengubah ISO asli dan hanya menyalin initrd, bukan seluruh ISO.

Jika loop device tidak tersedia (WSL/container), skrip otomatis memakai ekstraksi selektif sebagai fallback: hanya `live/`, `casper/`, `install*/`, `cde/`, dan file boot lain yang disalin; `payload/`, `pool/`, `dists/`, `EFI/`, dan `firmware/` dilewati. Setelan terkait:

```
PXE_ISO_STREAM_MODE="loop_nfs"   # loop_nfs | auto | extract
PXE_ISO_MOUNT_DIR="iso-mounted"
PXE_PATCH_INITRD_ENABLE="true"   # perbaiki direktori root yang hilang
PXE_PATCHED_INITRD_DIR="patched"
PXE_EXTRACT_FULL_ISO="false"     # hanya untuk fallback
PXE_MAX_EXTRACT_FILE_MB="700"    # hanya untuk fallback
PXE_LIVE_STREAM_MODE="nfs"       # nfs | httpfs | fetch | both
PXE_NFS_MEDIA_ENABLE="true"
PXE_NFS_MEDIA_OPTIONS="nfsvers=3"
PXE_LIVE_OVERLAY_SIZE="20%"
PXE_LIVE_RAMDISK_SIZE="10%"
```

Saat startup, semua mount lama dilepas dan semua direktori `extracted/` dihapus, sehingga ISO selalu disiapkan ulang. Saat skrip ditutup, crash, atau menerima SIGINT/SIGTERM/SIGHUP/SIGQUIT, semua layanan yang dibuat skrip dimatikan: HTTP server, NFS export, ISO loop mount, dnsmasq (termasuk child root), dan aturan NAT yang ditandai.

### 2. Menu yang Dihasilkan

- **`boot/pxelinux.cfg/default`** — menu untuk Legacy BIOS (format standar syslinux)
- **`boot/uefi_menu.txt`** — menu iPXE untuk UEFI/Secure Boot

Keduanya diperbarui otomatis setiap kali ada perubahan file ISO di folder `isos/`. Keduanya memakai entri `DEFAULT` yang eksplisit (streaming ISO pertama), sehingga menu tidak memilih entri `local` sendiri.

### 3. Media untuk Installer Debian/i386

ISO installer Debian memakai kernel + initrd dari ISO itu sendiri (`install.386/vmlinuz` dan `install.386/initrd.gz`), diakses melalui mount ISO di host. Folder `netboot/` sudah dihapus — tidak ada kernel/initrd netboot bundled.

ISO live (Clonezilla, Debian Live, megabot) memakai `vmlinuz`/`initrd.img` hasil mount dengan media melalui jaringan. Semua memakai NFS (`netboot=nfs nfsroot=...`) supaya squashfs 300–500 MB tidak masuk ramfs dan menghabiskan RAM client.

Secara default `PXE_NFS_MEDIA_ENABLE="true"`, `PXE_LIVE_STREAM_MODE="nfs"`, dan `PXE_CLONEZILLA_ISCSI_TARGET=""`, sehingga proyek ini berdiri sendiri: squashfs **tidak** diunduh ke ramfs, melainkan direktori live hasil mount diakses lewat NFS (initrd sudah berisi `nfsmount` dan modul nfs). Saat startup, skrip menambahkan export runtime read-only untuk direktori tersebut; tidak perlu mengubah `/etc/exports`. Set `PXE_NFS_MEDIA_ENABLE="false"` atau `PXE_LIVE_STREAM_MODE="fetch"` untuk kembali ke `fetch=http://...`. `PXE_CLONEZILLA_NFS_ENABLE` tetap diterima sebagai alias lama.

Target iSCSI hanya bisa dipakai jika layanan iSCSI iVentoy sedang berjalan; karena iVentoy dan dnsmasq proyek ini sama-sama memakai UDP/69, keduanya tidak bisa aktif bersamaan. Isi `PXE_CLONEZILLA_ISCSI_TARGET` hanya saat iVentoy memang menyala, dengan nilai `iqn.2026-05.com.iventoy:img<image-id>`.

Catatan penting: parameter live-boot harus memakai `dhcp` (tanpa `ip=`). `ip=dhcp` ditafsirkan sebagai alamat statis oleh initramfs Clonezilla/Debian Live dan menyebabkan `ip: can't find device 'dhcp'`.

### 4. Server yang Dijalankan

| Server | Fungsi | Port |
|--------|--------|------|
| **dnsmasq** (bundled) | DHCP + TFTP | UDP 67 / 69 |
| **HTTP Server** (Python) | Streaming berkas untuk mode Low-RAM dan endpoint recovery | TCP 8085 (dapat diubah) |

---

## Instalasi & Persiapan

### 1. Salin file konfigurasi

```bash
cp .env.example .env
nano .env
```

Sesuaikan nilai berikut:

- `TFTP_DIR` — path absolut folder `boot/` proyek ini
- `PXE_INTERFACE` — nama interface jaringan (cek dengan `ip link`)
- `PXE_SERVER_IP` — IP statis server di jaringan PXE
- `PXE_DHCP_START` / `PXE_DHCP_END` — rentang IP DHCP (untuk mode `full`)
- `PXE_DHCP_MODE` — pilih `full` (host ini sebagai DHCP), `pxe_only` (proxyDHCP; IP/gateway/DNS tetap dari DHCP eksternal), atau `external` (host ini **hanya** TFTP/HTTP, tanpa DHCP sama sekali)
- `PXE_MAX_MEMDISK_MB` — batas ukuran ISO untuk boot via memdisk

Jika memakai DHCP eksternal dan client menampilkan `no filename found` / `PXE-E53: No boot filename received`, berarti opsi 67 pada DHCP eksternal kosong. Ada dua solusi:

1. Biarkan `PXE_DHCP_MODE="pxe_only"` — dnsmasq menjawab hanya nama file boot lewat proxyDHCP, DHCP eksternal tetap memberi IP.
2. Set `PXE_DHCP_MODE="external"` lalu isi manual pada DHCP eksternal:
   - opsi 66 (TFTP server) = nilai `PXE_SERVER_IP`
   - opsi 67 (boot filename) = `pxelinux.0` untuk legacy BIOS, atau `ipxe.efi` untuk UEFI

Mode `external` juga dipakai jika DHCP eksternal tidak bisa berjalan berdampingan dengan proxyDHCP.

Contoh konfigurasi pada DHCP eksternal (ISC dhcpd):

```conf
next-server 10.42.0.1;
filename "pxelinux.0";          # legacy BIOS
# filename "ipxe.efi";          # UEFI
```

Untuk dnsmasq di mesin/router lain:

```conf
dhcp-option=66,10.42.0.1
dhcp-boot=pxelinux.0,,10.42.0.1
```

Ganti `10.42.0.1` sesuai `PXE_SERVER_IP`.

### 2. Pastikan interface memiliki IP statis

Server PXE **harus** memiliki alamat IP statis pada interface yang digunakan (sesuai `PXE_SERVER_IP`). Contoh:

```bash
sudo ip addr add 192.168.254.2/24 dev enp45s0
sudo ip link set enp45s0 up
```

### 3. Letakkan file ISO

Tempatkan file `.iso` di dalam folder `isos/`. File ISO tidak akan ter-commit ke git (sudah diabaikan oleh `.gitignore`).

### 4. Jalankan skrip

```bash
python isolisting.py
```

Skrip akan:

1. Meminta hak administrator (pkexec/sudo) untuk menjalankan dnsmasq
2. Menghentikan proses dnsmasq lama yang bentrok
3. Memeriksa dan mengunduh file boot jika belum ada
4. Menjalankan HTTP server untuk streaming dan endpoint recovery
5. Memantau folder `isos/` dan memperbarui menu secara otomatis

Tekan **Ctrl+C** untuk menghentikan semua layanan dengan bersih.

### Satu server, proses selalu dibersihkan

Saat startup, `isolisting.py` menghentikan launcher `isolisting.py` lama (TERM, lalu KILL jika bandel). Jika lock single-instance masih dipegang proses hidup yang tidak cocok berdasarkan nama, PID yang tercatat di file lock juga dibunuh dan pengambilan lock dicoba ulang — skrip tidak pernah keluar hanya karena ada instance lain. Setelah itu semua proses dnsmasq yang tersisa dan proses apa pun yang memakai port HTTP dimatikan sebelum layanan dinyalakan. Saat shutdown (Ctrl+C, SIGTERM/SIGHUP/SIGQUIT, crash, atau keluar normal), skrip menghentikan layanan miliknya lalu melakukan sweep yang sama, sehingga tidak ada dnsmasq, export NFS, mount, aturan NAT, atau listener HTTP yang tertinggal.

---

## Konfigurasi (`.env`)

`.env` adalah satu-satunya sumber konfigurasi: dibaca oleh `isolisting.py` **dan** oleh semua skrip shell di proyek ini (`install.sh`, `scripts/setup-peoplebot-guest.sh`). Saat skrip dijalankan lewat `curl | bash`, `isolisting.py` menyuntikkan nilai `GUEST_*` ke dalam skrip yang dikirim, sehingga guest tetap memakai konfigurasi host yang sama. Opsi CLI selalu menang atas nilai `.env`.

Salin `.env.example` ke `.env` lalu isi nilai sesuai lingkungan Anda. Berikut daftar variabelnya:

| Variabel | Contoh Nilai | Deskripsi |
|----------|--------------|-----------|
| `TFTP_DIR` | `/home/luminaire/Megabot-Installer/boot/` | Folder dasar TFTP (path absolut) |
| `ISO_DIR_NAME` | `../isos` | Folder file ISO (relatif terhadap `TFTP_DIR`, yaitu root proyek) |
| `EXTRACT_DIR_NAME` | `extracted` | Folder hasil ekstraksi (fallback) |
| `CFG_DIR_NAME` | `pxelinux.cfg` | Folder konfigurasi PXE |
| `CFG_FILE_NAME` | `default` | Nama file menu PXE |
| `PXE_ISO_MOUNT_DIR` | `iso-mounted` | Folder mount loop ISO yang diekspor via NFS |
| `PXE_PATCHED_INITRD_DIR` | `patched` | Folder initrd hasil patch |
| `UEFI_IPXE_URL` | package Arch Linux ipxe | Sumber unduh `ipxe.efi` |
| `UEFI_SHIM_URL` | package Arch Linux shim | Sumber unduh `shimx64.efi` |
| `UEFI_GRUB_URL` | package Ubuntu signed grub | Sumber unduh `grubx64.efi` (file `.deb`) |
| `PXE_INTERFACE` | `enp0s20f0u3u4u1` | Interface jaringan untuk dnsmasq |
| `PXE_SERVER_IP` | `192.168.1.110` | IP server TFTP/HTTP |
| `PXE_DHCP_START` | `192.168.1.100` | Awal rentang DHCP (mode `full`) |
| `PXE_DHCP_END` | `192.168.1.200` | Akhir rentang DHCP (mode `full`) |
| `PXE_DHCP_MODE` | `external` | `full` = dnsmasq DHCP server; `pxe_only` = proxyDHCP; `external` = TFTP/HTTP saja, DHCP eksternal mengisi opsi 66/67 |
| `PXE_DHCP_LEASE_TIME` | `12h` | Masa sewa DHCP (mode `full`) |
| `PXE_DHCP_GATEWAY` | `192.168.1.1` | Gateway yang diiklankan ke client (kosong = deteksi otomatis) |
| `PXE_DHCP_DNS` | `8.8.8.8,1.1.1.1` | DNS untuk client (kosong = deteksi otomatis) |
| `PXE_INTERNET_SHARING_ENABLE` | `true` | Aktifkan IP forwarding + NAT di host |
| `PXE_HTTP_PORT` | `8085` | Port HTTP streaming |
| `PXE_ISO_STREAM_MODE` | `loop_nfs` | `loop_nfs` = stream ISO dari host; `auto` = fallback ekstraksi; `extract` = paksa ekstraksi |
| `PXE_PATCH_INITRD_ENABLE` | `true` | Tambahkan overlay cpio untuk direktori root yang hilang |
| `PXE_EXTRACT_FULL_ISO` | `false` | Hanya untuk fallback: ekstrak seluruh ISO |
| `PXE_MAX_EXTRACT_FILE_MB` | `700` | Batas ukuran file saat fallback selektif |
| `PXE_LIVE_STREAM_MODE` | `nfs` | `nfs` / `httpfs` / `fetch` / `both` |
| `PXE_NFS_MEDIA_ENABLE` | `true` | Mount media live via NFS (RAM rendah) |
| `PXE_NFS_CLIENT_NETWORK` | *(kosong)* | Jaringan client untuk export NFS (kosong = deteksi otomatis) |
| `PXE_NFS_MEDIA_OPTIONS` | `nfsvers=3` | Opsi NFS client (UDP; `,tcp` memicu "NFS over TCP not available" di Clonezilla i686) |
| `PXE_BOOT_DEBUG` | `false` | Tampilkan trace shell initramfs di konsol serial VM |
| `PXE_LIVE_OVERLAY_SIZE` | `20%` | Ukuran overlay client |
| `PXE_LIVE_RAMDISK_SIZE` | `10%` | Ukuran ramdisk client |
| `PXE_ISCSI_PORTAL` | `192.168.1.110,3260` | Portal iSCSI untuk media Clonezilla |
| `PXE_CLONEZILLA_ISCSI_TARGET` | *(kosong)* | IQN target iSCSI (kosong = fallback ke HTTP) |
| `PXE_CLONEZILLA_NFS_ENABLE` | `true` | Alias lama untuk `PXE_NFS_MEDIA_ENABLE` |
| `PXE_MAX_MEMDISK_MB` | `100` | Batas ukuran ISO untuk boot via memdisk |
| `DNSMASQ_BIN` | *(kosong)* | Path binary dnsmasq (kosong = gunakan bundled) |
| `DNSMASQ_SRC_URL` | thekelleys.org.uk | Sumber source dnsmasq jika perlu build ulang |
| `PXE_GUEST_SETUP_SCRIPT` | `scripts/setup-peoplebot-guest.sh` | Path skrip post-install yang disajikan via HTTP |
| `PXE_GUEST_PAYLOAD` | `recovery/payload/guest-payload.tar.gz` | Path payload recovery |
| `PXE_GUEST_PACKAGES` | `recovery/manifests/guest-packages.txt` | Path daftar paket guest |
| `PXE_GUEST_SERVICES` | `recovery/manifests/guest-enabled-services.txt` | Path daftar layanan guest |
| `GUEST_USER` | `peoplebot` | User login guest |
| `GUEST_PASSWORD` | `peoplebot` | Password user guest |
| `GUEST_HOSTNAME` | `megabot` | Hostname guest |
| `GUEST_DOMAIN` | `megabot-peoplebot.tech` | Domain pencarian DNS guest |
| `GUEST_IFACE` | `enp0s3` | Interface jaringan guest |
| `GUEST_IP` | `192.168.1.108` | IP statis guest |
| `GUEST_GATEWAY` | `192.168.1.1` | Gateway guest |
| `GUEST_DNS` | `192.168.1.1;1.1.1.1;` | DNS guest (dipisah `;` atau `,`) |
| `GUEST_BASE_URL` | `http://192.168.1.110:8085` | URL server untuk `curl \| bash` dan unduhan aset |
| `GUEST_ASSET_DIR` | `/var/tmp/peoplebot-guest-assets` | Tempat aset hasil unduhan di guest |
| `GUEST_PAYLOAD` / `GUEST_PACKAGES` | *(kosong)* | Path lokal alternatif (kosong = unduh dari HTTP) |
| `GUEST_APT_ADD_REPOS` | `true` | Tambahkan repo Debian 12 (bookworm) `main contrib non-free non-free-firmware` + updates/security/backports sebelum `apt update` |
| `GUEST_APT_UPGRADE` | `true` | Jalankan `apt-get upgrade` sebelum menginstal paket |
| `GUEST_RESCUEZILLA_REPO` | `true` | Bangun repo lokal khusus Rescuezilla dari `.deb` resmi GitHub |
| `GUEST_RESCUEZILLA_DEB_URL` | URL rilis 2.6.2 | Lokasi `.deb` Rescuezilla (bisa diganti ke server lokal) |
| `GUEST_SKIP_APT` / `GUEST_SKIP_NETWORK` | `false` | Lewati instalasi paket / konfigurasi jaringan |
| `GUEST_START_SERVICES` / `GUEST_FORCE_ARCH` | `true` / `false` | Jalankan layanan / paksa arsitektur |

File `.env.example` berisi variabel yang sama dengan semua nilai berupa placeholder.

---

## Dukungan Boot per Firmware

| Jenis Firmware | File yang Dibutuhkan | Keterangan |
|----------------|----------------------|------------|
| **Legacy BIOS** | `pxelinux.0`, `menu.c32`, `memdisk`, `logo.bmp` | Boot via syslinux |
| **Modern BIOS** | `ipxe.pxe`, `undionly.kpxe` | Boot via iPXE (opsional) |
| **UEFI BIOS** | `ipxe.efi` | Boot via iPXE UEFI |
| **UEFI Secure Boot** | `shimx64.efi` + `mmx64.efi` + `ipxe.efi` + `grubx64.efi` | shim → iPXE / shim → GRUB |

> Entri Direct ISO Boot, Netboot Online, dan extracted ISO sudah dihapus. Menu hanya berisi Boot from Local Hard Drive, Streaming ISO Boot, dan ISO Load to RAM (Memdisk).

---

## File Boot Bundled

Proyek ini menyertakan binary dnsmasq sehingga **tidak perlu menginstal dnsmasq di sistem host**. Binary ini di-build secara dinamis (hanya membutuhkan glibc yang ada di semua distribusi Linux) agar dapat mengenali nama interface via netlink.

Jika binary hilang, skrip akan otomatis:

1. Mengunduh source dnsmasq dari `DNSMASQ_SRC_URL`
2. Melakukan build dengan `gcc` dan `make`
3. Jika build gagal, menggunakan dnsmasq dari sistem (jika tersedia)

---

## Pemecahan Masalah

### "dnsmasq stopped unexpectedly"

Penyebab umum:

- Interface belum memiliki IP statis → tambahkan IP ke interface (lihat langkah 2)
- Port 67/69 masih dipakai proses lain → skrip akan menghentikan dnsmasq lama otomatis
- Hak akses ditolak → pastikan pkexec/sudo berfungsi

### "Address already in use" pada port HTTP

Port `PXE_HTTP_PORT` (8085) sedang digunakan. Ubah nilainya di `.env` atau hentikan proses yang memakainya:

```bash
ss -tlnp | grep 8085
```

### File EFI berukuran 0 byte

Hapus file tersebut, lalu jalankan ulang skrip — file akan diunduh ulang otomatis:

```bash
rm -f ipxe.efi shimx64.efi mmx64.efi grubx64.efi
python isolisting.py
```

### "could not patch initrd: compressed initrd segment not found"

Peringatan ini muncul saat initrd ISO tidak memiliki segmen terkompresi yang dikenali. Skrip kini mendeteksi **zstd, gzip, XZ, dan bzip2** (Clonezilla i686 memakai XZ, Debian netinst memakai gzip), jadi warning ini seharusnya tidak muncul lagi untuk ISO yang disertakan. Jika tetap muncul untuk ISO lain, boot masih dapat berjalan; hanya overlay cpio yang dilewati.

### Clonezilla di peoplebot: "Unable to mount /home/partimag"

Ada dua penyebab yang saling terkait:

1. `prep-ocsroot` mensyaratkan `/home/partimag` benar-benar menjadi **mountpoint**, bukan sekadar direktori kosong.
2. Clonezilla mencoba `mount -t cifs //192.168.254.100/backup ... vers=3.0`, tetapi kernel Ubuntu 12.04 di peoplebot adalah **3.2** dan tidak mendukung SMB2/SMB3. Hasilnya `mount error(95): Operation not supported`.

Solusinya: siapkan share Samba di host dengan SMB1/NTLM, pasang manual di robot memakai `vers=1.0,sec=ntlmssp`, lalu jalankan Clonezilla dengan opsi `-k` supaya tidak mencoba mount ulang.

#### 1. Share Samba di host (192.168.254.100)

```bash
sudo mkdir -p /srv/samba/backup
sudo chown luminaire:luminaire /srv/samba/backup
sudo chmod 775 /srv/samba/backup

# Tambahkan ke /etc/samba/smb.conf
[backup]
   comment = Clonezilla images for peoplebot
   path = /srv/samba/backup
   browseable = yes
   read only = no
   valid users = luminaire
   create mask = 0664
   directory mask = 0775
```

Agar kernel 3.2 bisa negosiasi, di bagian `[global]` tambahkan/ubah:

```ini
   server min protocol = NT1
   ntlm auth = yes
```

> **Catatan keamanan:** SMB1/NTLMv1 hanya diperlukan karena robot masih memakai kernel 3.2. Batasi akses port 139/445 hanya dari `192.168.254.1` jika firewall tersedia.

Lalu daftarkan pengguna Samba dan restart **service `smb.service`** (bukan `smbd.service`):

```bash
sudo smbpasswd -a luminaire
sudo smbpasswd -e luminaire
sudo systemctl restart smb.service
testparm -s | grep -A9 '^\[backup\]'
```

#### 2. Mount permanen di peoplebot

Instal helper CIFS dan simpan kredensial:

```bash
sudo apt-get install -y cifs-utils
sudo mkdir -p /home/partimag

sudo tee /etc/samba/backup.creds >/dev/null <<'EOF'
username=luminaire
password=nf125sc
domain=WORKGROUP
EOF
sudo chmod 600 /etc/samba/backup.creds
```

Jika sebelumnya mengikuti prosedur loop image lama, hapus entri lama lebih dulu:

```bash
sudo sed -i '/partimag/d' /etc/fstab
```

Tambahkan mount CIFS ke `/etc/fstab`:

```bash
echo '//192.168.254.100/backup /home/partimag cifs credentials=/etc/samba/backup.creds,vers=1.0,sec=ntlmssp,iocharset=utf8,_netdev 0 0' | sudo tee -a /etc/fstab
sudo mount -a
mountpoint /home/partimag   # harus: "/home/partimag is a mountpoint"
```

#### 3. Jalankan Clonezilla lewat SSH

Gunakan PTY agar menu `dialog`/`whiptail` tampil, dan **`-k`** untuk melewati `prep-ocsroot` karena `/home/partimag` sudah dipasang:

```bash
ssh -tt peoplebot@192.168.254.1 'sudo clonezilla -k -l en'
```

Hasil image tersimpan di `/home/partimag` (share `//192.168.254.100/backup`). Karena entri `/etc/fstab` bersifat persisten, mount otomatis kembali setelah reboot.

#### 4. Backup batch tanpa reboot (mode `dd`)

Root LV `peoplebot-root` aktif dan tidak bisa diclone dengan `partclone.ext4`; VG juga tidak punya free extent untuk snapshot. Karena itu image dibuat crash-consistent dengan `dd` seluruh blok, dikompresi `gzip`.

Stack lama di peoplebot memerlukan penyesuaian di `/etc/drbl/drbl-ocs.conf`:

```bash
# partclone 0.2.43 tidak mendukung -z (bucket size)
PARTCLONE_SAVE_OPT_INIT=""
PARTCLONE_RESTORE_OPT_INIT=""
PARTCLONE_RESTORE_ONTHEFLY_OPT_INIT=""

# pakai dd asli, bukan partclone.dd (versi ini mencetak usage tanpa -c)
S2S_IMAGE_PROG_IN_OCS="dd"
dd_report_interval="20"
```

Jangan pakai `-z1p` (`pigz 2.1.6` tidak mengenal `--rsyncable`). Gunakan `-z1` agar memakai `gzip 1.4` yang mendukung opsi tersebut. Jalankan lewat SSH tanpa PTY:

```bash
ssh -o IdentitiesOnly=yes -i ~/.ssh/peoplebot_clone_key \
  -o PubkeyAcceptedAlgorithms=+ssh-rsa \
  -o HostKeyAlgorithms=+ssh-rsa,rsa-sha2-256,rsa-sha2-512 \
  peoplebot@192.168.254.1 \
  'IMG="peoplebot-full-$(date +%Y%m%d-%H%M%S)";
   echo peoplebot | sudo -S -p "" nohup /usr/sbin/ocs-sr \
     -b -or /home/partimag -noabo -sfsck -senc \
     -q1 -j2 -z1 -nogui -p command savedisk "$IMG" sda \
     >/tmp/clonezilla-backup-$IMG.log 2>&1 &'
```

Arti opsi penting: `-q1` memaksa `dd`, `-j2` menyalin data tersembunyi (MBR track), `-z1` gzip, `-nogui` batch, dan `-p command` mencegah reboot/poweroff setelah selesai.

Pantau progres langsung dari log (statistik `dd` muncul tiap 20 detik lewat SIGUSR1) dan ukuran berkas:

```bash
tail -f /tmp/clonezilla-backup-<IMG>.log
ls -lh /home/partimag/<IMG>/*.dd-img.*
```

Image akhir harus berisi `disk`, `sda-pt.sf`, `sda-mbr`, `sda-hidden-data-after-mbr`, `blkdev.list`, `blkid.list`, `dmraid.table`, `lvm_peoplebot.conf`, `peoplebot-root.dd-img.*`, dan `peoplebot-root-size`. Jangan reboot atau mematikan robot saat proses berjalan; hentikan hanya bila gagal, lalu hapus folder image yang rusak sebelum mencoba lagi.

---

## Platform yang Didukung

### Linux (Native)

Proyek ini dirancang untuk dijalankan secara native di sistem Linux. Semua berkas dan binary yang diperlukan sudah termasuk di proyek:

- Distribusi berbasis Arch / Ubuntu / Debian
- Binary dnsmasq sudah dibundling (tidak perlu instalasi eksternal)
- Skrip Python `isolisting.py` berjalan dengan Python 3 standar
- Server TFTP/HTTP melalui modul bawaan Python
- Konfigurasi jaringan melalui perintah `ip` (seperti `ip link`, `ip addr`)

Untuk menjalankan di Linux:

```bash
# Pastikan Python 3 tersedia
python3 --version

# Jalankan skrip
python3 isolisting.py
```

### Windows (melalui WSL2)

Proyek ini dapat dijalankan di Windows menggunakan **Windows Subsystem for Linux (WSL2)**.

**Persyaratan:**

- Windows 10/11 dengan dukungan WSL2
- Akses administrator untuk mengonfigurasi jaringan

**Cara menginstal:**

```powershell
# Aktifkan WSL jika belum
wsl --install

# Perbarui WSL
wsl --update

# Clone proyek ke folder yang dapat diakses WSL
git clone https://github.com/vpratama/Peoplebot-Megabot-OS-Installer-Tools.git
cd Peoplebot-Megabot-OS-Installer-Tools
```

Lalu di terminal WSL:

```bash
python3 isolisting.py
```

**Catatan penting untuk Windows/WSL:**

- Konfigurasi IP statis perlu di-set di dalam sesi WSL, bukan dari PowerShell
- Gunakan `ip addr add ...` dan `ip link set ...` di dalam terminal WSL
- Port forwarding mungkin diperlukan jika diakses dari luar WSL
- Letakkan file ISO di folder yang dapat diakses baik Windows maupun WSL (misalnya `\\wsl$\distro\home\user\...`)

### Perbedaan Utama Antara Platform

| Fitur | Linux (Native) | Windows (WSL2) |
|-------|----------------|----------------|
| Binary dnsmasq | Sudah termasuk, langsung jalan | Sudah termasuk, jalan di WSL |
| Konfigurasi jaringan | Perintah `ip` langsung | Perintah `ip` di terminal WSL |
| Akses port | Langsung dari host | Perlu cek IP WSL (`ip addr show eth0`) |
| File ISO | Path absolut langsung | Gunakan path `\\wsl$\` atau folder bersama |
| Pengelolaan layanan | `Ctrl+C` menghentikan semuanya | `Ctrl+C` di terminal WSL |

---

## Spesifikasi & Persyaratan

### Persyaratan Umum

- **Python 3.8+** — untuk menjalankan `isolisting.py`
- **Binary dnsmasq** — sudah dibundling dalam proyek (tidak perlu instalasi di host)
- **Ruang disk** ± 2 GB untuk file ISO dan konten hasil mount/ekstraksi
- **Interface jaringan** — IP statis disarankan pada interface server PXE

### Persyaratan Linux (Native)

- **Sistem operasi**: distribusi Linux (Arch, Ubuntu, Debian, CentOS, dll.)
- **Python**: paket `python3` terpasang
- **Perintah ip**: paket `iproute2` untuk konfigurasi jaringan (`ip link`, `ip addr`)
- **Hak akses**: root/sudo untuk dnsmasq dan konfigurasi jaringan

Instalasi di Linux:

```bash
# Debian/Ubuntu-based
sudo apt update
sudo apt install -y python3 iproute2

# Arch-based
sudo pacman -S --needed python3 iproute2

# Verifikasi
python3 --version
ip --version
```

### Persyaratan Windows (WSL2)

- **Windows 10/11** dengan WSL2 aktif
- **Kernel WSL2** — harus WSL2 (bukan WSL1)
- **Python 3** — tersedia di dalam distribusi WSL
- **Akses jaringan** — koneksi internet untuk mengunduh file boot jika diperlukan

Instalasi di Windows (WSL2):

```powershell
# Aktifkan WSL jika belum
wsl --install

# Restart komputer setelah instalasi

# Di dalam terminal WSL (Ubuntu):
sudo apt update
sudo apt install -y iproute2

# Verifikasi di dalam WSL
python3 --version
ip --version
```

### Persyaratan File ISO

- **Format**: file `.iso` yang kompatibel dengan boot PXE
- **Ukuran**:
  - ≤ `PXE_MAX_MEMDISK_MB`: boot via Memdisk (dimuat ke RAM)
  - > `PXE_MAX_MEMDISK_MB`: boot via Streaming ISO (loop mount + NFS; fallback ekstraksi selektif)
- **Minimum**: satu file ISO agar menu boot menampilkan pilihan

### Logo Menu Boot

- **logo.bmp** — gambar latar menu boot (sudah termasuk di proyek)
- Ditempatkan di root proyek
- Dikonfigurasi melalui `MENU BACKGROUND logo.bmp` di `pxelinux.cfg/default`

---

## Lisensi & Catatan

Proyek ini dibuat untuk kebutuhan deployment sistem Peoplebot dan Megabot. File ISO dan komponen boot (syslinux, iPXE, shim, dnsmasq) tunduk pada lisensi masing-masing.

---

*Peoplebot-Megabot OS Installer Tools — Solusi Instalasi Sistem Melalui Jaringan*
