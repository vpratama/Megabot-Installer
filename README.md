# Megabot-Installer

![Logo Megabot-Installer](logo.png)

Penyedia layanan **netboot PXE** untuk mesin klien BIOS lama (misalnya `Patrolbot-v1`) agar bisa memilih boot ke harddisk atau langsung boot dari berkas ISO di dalam folder `isos/` melalui ramdisk. Server memakai **ProxyDHCP dalam proses** dan **dnsmasq hanya untuk TFTP**, sehingga DHCP eksternal tetap menjadi otoritas pemberi alamat IP.

## Fitur utama

- Menu PXELINUX bergaya GRUB dengan entri:
  1. `Boot ke Harddisk`
  2. `Boot ISO <nama-iso> lewat RAM`
  3. dan seterusnya, mengikuti jumlah ISO yang ditemukan.
- Deteksi ISO **dinamis** dari folder `isos/`; nama ISO tidak perlu ditentukan manual.
- Boot ISO memakai `MEMDISK` dengan `iso raw`, jadi installer di dalam ISO dijalankan dari RAM.
- Dukungan klien Etherboot/Patrolbot yang tidak mengirim opsi DHCP 93.
- Semua aset, konfigurasi, log, dan PID berada di dalam direktori proyek. Tidak memakai `/srv/tftp` atau `/etc/dnsmasq.d`.
- Wallpaper layar lebar `1366x768` dibuat dari `logo.bmp` menjadi `grub-menu.png`.
- Berkas iPXE (`undionly.kpxe`, `ipxe.pxe`, `boot.ipxe`) tetap disimpan sebagai aset, tetapi loader menu yang dipakai klien nyata adalah `pxelinux.0`.
- Pembersihan (`--cleanup`) hanya menyentuh proses dan berkas runtime milik proyek ini.

## Struktur proyek

```text
Megabot-Installer/
├── netboot.py                  # titik masuk CLI
├── netboot/                    # paket MVP: model/, view/, presenter/, services/
├── dnsmasq/                    # konfigurasi, log, dan PID yang dibuat saat runtime
├── isos/                       # sumber ISO yang ditemukan secara dinamis
├── pxelinux.cfg/default        # menu PXELINUX yang dibuat ulang oleh netboot.py
├── pxelinux.0                  # network bootstrap program yang dipakai klien
├── memdisk                     # memuat ISO ke RAM
├── *.c32                       # modul menu PXELINUX
├── logo.png                    # logo proyek (gambar pada README ini)
├── logo.bmp                    # sumber wallpaper menu
├── grub-menu.png               # latar 1366x768
├── grub-menu-640x480.png       # latar cadangan
├── boot.ipxe                   # skrip menu iPXE yang tetap disimpan
└── README.md
```

## Persyaratan

- Linux dengan Python 3.
- `dnsmasq` dan berkas SYSLINUX (`pxelinux.0`, modul `.c32`, `memdisk`) tersedia di sistem.
- Akses `root`/`sudo` (`CAP_NET_RAW`) karena server menyadap UDP `67` secara pasif lewat `AF_PACKET` (ProxyDHCP) dan menjalankan TFTP di UDP `69`.
- Antarmuka LAN dengan alamat IP server, misalnya `enp45s0` dengan `10.42.0.1/24`.
- Klien dengan BIOS/PXE **Legacy**, bukan UEFI.

## Menjalankan server

```bash
cd /path/ke/Megabot-Installer
sudo python3 netboot.py --interface enp45s0
```

Server berjalan di **latar depan** dan memblokir terminal. Tekan `Ctrl+C` untuk menghentikannya; proses dnsmasq proyek dan ProxyDHCP akan dibersihkan otomatis.

DHCP eksternal (misalnya NetworkManager/router) tetap memberi lease IP. Server ini hanya mengirim data berkas boot lewat ProxyDHCP dan menyajikan berkas lewat TFTP.

### Opsi yang sering dipakai

```bash
python3 netboot.py --help
```

- `--interface enp45s0` — antarmuka LAN yang dipakai.
- `--server-ip 10.42.0.1` — paksa IP server jika deteksi otomatis tidak sesuai.
- `--menu-timeout 10000` — batas waktu menu dalam milidetik.
- `--menu-default local` — pilihan saat waktu habis; `debian` berarti ISO pertama.
- `--console-width 1366 --console-height 768` — geometri wallpaper.
- `--no-logo` — menu teks tanpa latar.
- `--status` — lihat status tanpa menghentikan proses apa pun.
- `--cleanup` — hentikan proses proyek dan hapus berkas runtime.

Opsi `--dhcp-authoritative` hanya katup darurat untuk kondisi tanpa DHCP eksternal. **Jangan dipakai** jika sudah ada otoritas DHCP di jaringan.

## Menu di klien

Setelah klien melakukan PXE boot, menu yang tampil dibuat dari isi `isos/`:

```text
1. Boot ke Harddisk
2. Boot ISO debian-bookworm-mini.iso lewat RAM
3. Boot ISO ghost-4-linux.iso lewat RAM
4. Boot ISO tiny-core-plus.iso lewat RAM
5. Boot ISO tiny-core.iso lewat RAM
```

Daftar di atas hanya contoh: setiap berkas `.iso` di `isos/` otomatis menjadi entri berikutnya, diurutkan menurut nama. Gunakan tombol panah dan `Enter`. Jika tidak ada pilihan sampai batas waktu, sistem memakai `--menu-default`.

## Pemeriksaan cepat

Di terminal lain, saat server berjalan:

```bash
cd /path/ke/Megabot-Installer

python3 netboot.py --status

curl -o /dev/null -v tftp://10.42.0.1/pxelinux.0
curl -o /dev/null -v tftp://10.42.0.1/pxelinux.cfg/default
curl -o /dev/null -v tftp://10.42.0.1/memdisk
curl -o /dev/null -v tftp://10.42.0.1/grub-menu.png
curl -o /dev/null -v tftp://10.42.0.1/isos/debian-bookworm-mini.iso

tail -f dnsmasq/dnsmasq.log dnsmasq/proxy-dhcp.log
```

## Pemecahan masalah

- **Klien meminta `pxelinux.0` tetapi log menuliskan `not found`**  
  Pastikan server dijalankan dengan `sudo` dan `pxelinux.0` benar-benar ada di akar proyek.

- **Latar menu hitam**  
  `MENU RESOLUTION` di `pxelinux.cfg/default` harus sama dengan ukuran `grub-menu.png`, yaitu `1366 768`. Periksa juga `curl tftp://10.42.0.1/grub-menu.png`.

- **Entri ISO gagal boot**  
  Pastikan `memdisk` dan ISO di `isos/` dapat dibaca oleh pengguna TFTP, serta klien memiliki RAM cukup untuk memuat ISO tersebut.

- **Klien Etherboot/Patrolbot tidak mendapat berkas boot**  
  Periksa `dnsmasq/proxy-dhcp.log`. Responder dalam proses sengaja menangani klien tanpa opsi 93 tanpa mengubah DHCP eksternal.

- **DHCP tidak bekerja setelah masuk ke ISO (misalnya Ghost4Linux)**
  Jalankan ulang server setelah pembaruan ini. Versi lama mengikat UDP `67` memakai `SO_REUSEADDR`/`SO_REUSEPORT` sehingga bisa menyedot DISCOVER/REQUEST klien di dalam ISO. Versi sekarang **tidak mengikat UDP `67`**: paket disadap pasif lewat `AF_PACKET`, dan hanya balasan PXE yang disuntikkan. Pastikan server berjalan dengan `sudo` (memerlukan `CAP_NET_RAW`), lalu periksa `sudo ss -lunp | grep ':67'`: yang boleh muncul adalah dnsmasq/NetworkManager milik ICS, bukan `python3 netboot.py`. Baris `Paket DHCP non-PXE diabaikan ... otoritas DHCP eksternal tetap menangani lease` di `dnsmasq/proxy-dhcp.log` adalah perilaku yang benar.

## Catatan

- Jangan menjalankan dua otoritas DHCP di satu jaringan.
- Jangan menghapus `logo.png`, `logo.bmp`, atau ISO yang sudah disediakan di `isos/`.
- Semua perubahan konfigurasi ditulis ulang oleh `netboot.py` saat server dijalankan, jadi file hasil generate tidak perlu disunting manual.
