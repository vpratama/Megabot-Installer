"""Penyiapan aset boot, konversi logo/ikon, dan pembuatan wallpaper."""

from __future__ import annotations

import shutil
from pathlib import Path

from .constants import (
    DEFAULT_CONSOLE_HEIGHT,
    DEFAULT_CONSOLE_WIDTH,
    GRUB_BACKGROUND,
    GRUB_BACKGROUND_SMALL,
    ISO_DIR,
    MEMDISK_CANDIDATES,
    MEMDISK_NAME,
    PXELINUX_CONFIG,
    PXELINUX_LOADER,
    PXELINUX_MODULES,
    SYSLINUX_SEARCH_DIRS,
)
from .utils import script_dir
from ..view.console import log, warn

def read_bmp_dimensions(path: Path):
    """Mengembalikan (lebar, tinggi) dari header BMP, atau (None, None) jika bukan BMP."""
    try:
        import struct
        with open(path, "rb") as f:
            header = f.read(54)
        if len(header) < 54 or header[0:2] != b"BM":
            return None, None
        w, h = struct.unpack_from("<ii", header, 18)
        return w, abs(h)
    except Exception:
        return None, None

def validate_bmp(path: Path):
    try:
        with open(path, "rb") as f:
            header = f.read(54)
        if len(header) < 54 or header[0:2] != b"BM":
            warn(f"{path} tidak tampak seperti BMP (header BM tidak ditemukan)")
            return False
        # BITMAPINFOHEADER: lebar di 18 (int32), tinggi di 22, bpp di 28 (uint16), kompresi di 30
        import struct
        width, height = struct.unpack_from("<ii", header, 18)
        bpp = struct.unpack_from("<H", header, 28)[0]
        compression = struct.unpack_from("<I", header, 30)[0]
        log(f"logo.bmp: {width}x{abs(height)} px, {bpp}-bit, kompresi={compression}, {path.stat().st_size} bita")
        if bpp not in (24, 32):
            warn(f"iPXE lebih cocok dengan BMP 24-bit atau 32-bit, ini {bpp}-bit - tetap bisa berfungsi; konversi jika menu tidak menampilkan gambar")
        if compression != 0:
            warn("Pendekode BMP iPXE mengharapkan data tanpa kompresi (BI_RGB=0). Simpan ulang sebagai BMP tanpa kompresi jika gambar gagal ditampilkan.")
        if path.stat().st_size > 8 * 1024 * 1024:
            warn("logo.bmp >8MB - TFTP akan lambat. Tetapkan 24/32-bit tanpa kompresi; berkas akan disesuaikan dengan latar lebar 1366x768 bergaya GRUB.")
        return True
    except Exception as e:
        warn(f"Gagal memvalidasi BMP {path}: {e}")
        return False

def _full_bleed_background(src: "Image.Image", width: int, height: int):
    """Buat latar yang benar-benar penuh dari logo, tanpa sisi hitam/kosong.

    Logo diperbesar sampai menutupi seluruh framebuffer sebagai latar buram, lalu
    versi tajamnya ditempatkan di tengah. Warna dasar diambil dari piksel logo
    sendiri sehingga area di sekitar logo tidak berubah menjadi hitam.
    """
    from PIL import Image, ImageFilter, ImageOps, ImageStat

    width = max(1, int(width))
    height = max(1, int(height))
    resample = getattr(Image, "Resampling", Image).LANCZOS
    rgba = src.convert("RGBA")

    if rgba.getchannel("A").getextrema()[0] < 255:
        contoh = rgba.resize((64, 64), resample)
        swatches = [p for p in contoh.getdata() if p[3] > 128]
        if swatches:
            dasar = tuple(sum(c[i] for c in swatches) // len(swatches) for i in range(3))
        else:
            dasar = (180, 184, 196)
    else:
        dasar = tuple(int(v) for v in ImageStat.Stat(rgba.convert("RGB")).mean)

    kanvas = Image.new("RGBA", (width, height), dasar + (255,))
    kanvas.alpha_composite(ImageOps.fit(rgba, (width, height), method=resample))
    latar = kanvas.convert("RGB").filter(
        ImageFilter.GaussianBlur(radius=max(6, min(width, height) // 40))
    )

    tajam = ImageOps.contain(rgba, (int(width * 0.62), int(height * 0.86)), method=resample)
    x = (width - tajam.width) // 2
    y = (height - tajam.height) // 2
    latar.paste(tajam.convert("RGB"), (x, y), tajam.getchannel("A"))
    return latar


def convert_logo_bmp(path: Path, width: int = DEFAULT_CONSOLE_WIDTH, height: int = DEFAULT_CONSOLE_HEIGHT):
    """Tulis logo.bmp sebagai BMP RGB penuh width x height tanpa area hitam.

    Sumber yang dipakai adalah logo.png (PNG asli dengan alpha) bila tersedia di
    direktori yang sama. Ini penting karena logo.bmp hasil konversi lama sudah
    berupa gradien gelap buram; mengubahnya lagi hanya akan memperpanjang areas
    gelap di tepi layar.
    """
    width = max(1, int(width))
    height = max(1, int(height))
    try:
        from PIL import Image
    except ImportError:
        warn("Pillow tidak tersedia - tidak dapat mengubah ukuran logo.bmp; memakai berkas asli")
        return False
    sumber = path.parent / "logo.png"
    if not sumber.is_file() or sumber.stat().st_size == 0:
        sumber = path
    try:
        with Image.open(sumber) as opened:
            gambar = _full_bleed_background(opened, width, height)
        gambar.save(path, "BMP")
        log(f"Mengubah logo.bmp menjadi RGB BMP {width}x{height} ({path.stat().st_size} bita) dari {sumber.name} - latar penuh tanpa sisi hitam")
        return True
    except Exception as e:
        warn(f"Gagal mengubah logo.bmp ke {width}x{height}: {e}")
        return False


def generate_placeholder_logo(dest: Path, width: int = DEFAULT_CONSOLE_WIDTH, height: int = DEFAULT_CONSOLE_HEIGHT):
    """Membuat BMP 24-bit sederhana dengan ukuran framebuffer bawaan (Pillow jika ada, jika tidak BMP murni)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        from PIL import Image, ImageDraw, ImageFont
        img = Image.new("RGB", (width, height), (18, 18, 24))
        draw = ImageDraw.Draw(img)
        # pita gradien
        for y in range(height):
            r = int(18 + (60 - 18) * y / height)
            g = int(18 + (40 - 18) * y / height)
            b = int(24 + (120 - 24) * y / height)
            draw.line([(0, y), (width, y)], fill=(r, g, b))
        # kotak di tengah
        draw.rectangle([80, height//2 - 130, width-80, height//2 + 130], outline=(255, 255, 255), width=3)
        try:
            font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 64)
            font_small = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 28)
        except Exception:
            font = ImageFont.load_default()
            font_small = font
        draw.text((width//2, height//2 - 40), "Megabot-Installer", font=font, anchor="mm", fill=(255, 255, 255))
        draw.text((width//2, height//2 + 30), "Menu Boot PXE - BIOS lama - PXELINUX", font=font_small, anchor="mm", fill=(200, 210, 255))
        draw.text((width//2, height//2 + 75), "1. Boot ke Harddisk    2. Boot dari ISO di folder isos", font=font_small, anchor="mm", fill=(255, 255, 255))
        img.save(dest, "BMP")
        log(f"Membuat logo.bmp sementara -> {dest} ({dest.stat().st_size} bita)")
        return dest
    except ImportError:
        pass
    # Cadangan: BMP murni Python, gradien vertikal, tanpa teks
    import struct
    row_size = (width * 3 + 3) & ~3
    img_size = row_size * height
    file_size = 54 + img_size
    with open(dest, "wb") as f:
        f.write(b"BM")
        f.write(struct.pack("<IHHI", file_size, 0, 0, 54))
        f.write(struct.pack("<IiiHHIIiiII", 40, width, height, 1, 24, 0, img_size, 2835, 2835, 0, 0))
        for y in range(height):
            # BMP disimpan dari bawah ke atas: tulis dari baris terbawah
            yy = height - 1 - y
            r = int(18 + (60 - 18) * yy / height)
            g = int(18 + (40 - 18) * yy / height)
            b = int(24 + (120 - 24) * yy / height)
            row = bytes([b, g, r]) * width
            row += b"\x00" * (row_size - width * 3)
            f.write(row)
    log(f"Membuat logo.bmp sementara (gradien, tanpa Pillow) -> {dest} ({dest.stat().st_size} bita)")
    return dest

def install_logo(logo_arg: str | None, tftp_root: Path, no_logo: bool, generate_logo: bool,
                 width: int = DEFAULT_CONSOLE_WIDTH, height: int = DEFAULT_CONSOLE_HEIGHT):
    """Temukan, salin, dan ubah ukuran logo.bmp sesuai geometri framebuffer. Mengembalikan True jika logo akan dipakai."""
    if no_logo:
        log("Logo dinonaktifkan (--no-logo) - hanya menu teks")
        return False
    dest = tftp_root / "logo.bmp"
    candidates = []
    if logo_arg:
        candidates.append(Path(logo_arg))
    candidates += [
        Path.cwd() / "logo.bmp",
        script_dir() / "logo.bmp",
        dest,
    ]
    src = None
    for c in candidates:
        if c and c.exists() and c.is_file() and c.stat().st_size > 0:
            src = c
            break
    if src is None:
        if generate_logo:
            log("logo.bmp tidak ditemukan - membuat placeholder...")
            generate_placeholder_logo(dest, width, height)
            validate_bmp(dest)
            return True
        warn("logo.bmp tidak ditemukan. Letakkan di akar proyek atau berikan --logo /path/ke/logo.bmp, atau pakai --generate-logo untuk placeholder.")
        warn("Melanjutkan dengan menu teks - boot.ipxe tetap akan mencoba TFTP logo.bmp dan beralih jika tidak ada.")
        # Blok logo tetap diaktifkan di boot.ipxe agar penambahan berkas kemudian langsung berfungsi tanpa menjalankan ulang skrip
        return True
    if src.resolve() != dest.resolve():
        tftp_root.mkdir(parents=True, exist_ok=True)
        shutil.copy(src, dest)
        log(f"Menyalin logo: {src} -> {dest}")
    else:
        log(f"Memakai logo yang sudah ada: {dest}")
    validate_bmp(dest)
    bmp_w, bmp_h = read_bmp_dimensions(dest)
    if (bmp_w, bmp_h) != (width, height):
        log(f"Mengubah ukuran logo.bmp dari {bmp_w}x{bmp_h} ke {width}x{height} untuk latar GRUB")
        convert_logo_bmp(dest, width, height)
        validate_bmp(dest)
    else:
        log(f"logo.bmp sudah {width}x{height} - latar yang ada tetap dipakai")
    return True

def _bmp_mask_shift(mask: int) -> int:
    shift = 0
    while mask and not (mask & 1):
        mask >>= 1
        shift += 1
    return shift

def _read_bmp_rgb_rows(path: Path):
    """Baca BMP sebagai baris RGB dari atas ke bawah. Menangani BI_RGB 24-bit dan BI_RGB/BITFIELDS 32-bit."""
    import struct
    data = path.read_bytes()
    if len(data) < 54 or data[:2] != b"BM":
        raise ValueError("bukan BMP")
    offset = struct.unpack_from("<I", data, 10)[0]
    dib_size = struct.unpack_from("<I", data, 14)[0]
    width, height = struct.unpack_from("<ii", data, 18)
    bpp = struct.unpack_from("<H", data, 28)[0]
    compression = struct.unpack_from("<I", data, 30)[0]
    if width <= 0 or height == 0:
        raise ValueError("dimensi BMP tidak valid")
    abs_h = abs(height)
    bytes_per_pixel = bpp // 8
    if bytes_per_pixel not in (3, 4):
        raise ValueError(f"bpp BMP tidak didukung {bpp}")
    row_size = (width * bpp + 31) // 32 * 4
    if offset + row_size * abs_h > len(data):
        raise ValueError("data piksel BMP terpotong")
    if bpp == 24 and compression == 0:
        masks = (0x00ff0000, 0x0000ff00, 0x000000ff)
    elif bpp == 32 and compression in (0, 3):
        if compression == 3 and dib_size >= 108:
            masks = struct.unpack_from("<III", data, 54)
        else:
            masks = (0x00ff0000, 0x0000ff00, 0x000000ff)
    else:
        raise ValueError(f"format BMP tidak didukung bpp={bpp} kompresi={compression}")
    shifts = [_bmp_mask_shift(m) for m in masks]
    maxes = [max(1, m >> s) for m, s in zip(masks, shifts)]
    rows = []
    for y in range(abs_h):
        src_y = (abs_h - 1 - y) if height > 0 else y
        row_start = offset + src_y * row_size
        out = bytearray()
        for x in range(width):
            p = row_start + x * bytes_per_pixel
            pix = int.from_bytes(data[p:p + bytes_per_pixel], "little")
            rgb = []
            for mask, shift, mx in zip(masks, shifts, maxes):
                rgb.append(min(255, ((pix & mask) >> shift) * 255 // mx))
            out.extend(rgb)
        rows.append(bytes(out))
    return width, abs_h, rows

def _write_bmp24(dest: Path, width: int, height: int, rows):
    """Tulis baris RGB dari atas ke bawah sebagai BMP 24-bit tanpa kompresi yang bisa ditampilkan iPXE."""
    import struct
    row_size = (width * 3 + 3) & ~3
    pixel_size = row_size * height
    header = bytearray(54)
    struct.pack_into("<2sIHHI", header, 0, b"BM", 54 + pixel_size, 0, 0, 54)
    struct.pack_into("<IiiHHIIiiII", header, 14, 40, width, height, 1, 24, 0, pixel_size, 2835, 2835, 0, 0)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(dest, "wb") as f:
        f.write(header)
        for row in reversed(rows):  # baris BMP disimpan dari bawah ke atas
            bgr = bytearray()
            for i in range(0, len(row), 3):
                bgr.extend((row[i + 2], row[i + 1], row[i]))
            bgr.extend(b"\x00" * (row_size - len(bgr)))
            f.write(bgr)

def render_grub_background(src: Path, dest: Path, width: int, height: int):
    """Render logo.bmp menjadi PNG RGB penuh dengan ukuran konsol framebuffer."""
    from PIL import Image

    width = max(1, int(width))
    height = max(1, int(height))
    with Image.open(src) as opened:
        im = opened.convert("RGBA")
    if im.size == (width, height):
        gambar = im.convert("RGB")
    else:
        gambar = _full_bleed_background(im, width, height)
    gambar.save(dest, "PNG", optimize=True)
    log(f"Merender {dest} ({dest.stat().st_size} bita, {width}x{height}) - latar penuh tanpa sisi hitam")


def prepare_grub_background(tftp_root: Path, use_logo: bool,
                            width: int = DEFAULT_CONSOLE_WIDTH,
                            height: int = DEFAULT_CONSOLE_HEIGHT):
    """Buat latar PNG bergaya GRUB dan cadangan 640x480.

    Mengembalikan nama berkas yang dipakai di boot.ipxe, atau None jika tidak ada wallpaper.
    """
    if not use_logo:
        return None
    src = tftp_root / "logo.bmp"
    dest = tftp_root / GRUB_BACKGROUND
    if not src.exists() or src.stat().st_size == 0:
        if dest.exists() and dest.stat().st_size > 0:
            log(f"Memakai latar proyek yang sudah ada: {dest}")
            return dest.name
        return None
    try:
        render_grub_background(src, dest, width, height)
        render_grub_background(src, tftp_root / GRUB_BACKGROUND_SMALL, 640, 480)
        return dest.name
    except ImportError:
        if dest.exists() and dest.stat().st_size > 0:
            log(f"Pillow tidak tersedia - memakai latar proyek yang sudah ada: {dest}")
            return dest.name
        warn("Pillow tidak tersedia dan tidak ada latar GRUB - beralih ke menu teks")
        return None
    except Exception as e:
        warn(f"Gagal menyiapkan {GRUB_BACKGROUND} ({e})")
        if dest.exists() and dest.stat().st_size > 0:
            log(f"Memakai latar proyek yang sudah ada: {dest}")
            return dest.name
        return None

def discover_iso_files(tftp_root: Path) -> list[Path]:
    """Temukan semua berkas .iso di folder isos milik proyek, diurutkan menurut nama.

    Penemuan dilakukan setiap kali skrip dijalankan agar entri menu selalu
    mengikuti isi folder isos. Berkas lain di folder yang sama tidak disentuh.
    """
    iso_dir = tftp_root / ISO_DIR
    if not iso_dir.is_dir():
        warn(f"Folder ISO tidak ditemukan: {iso_dir} - menu hanya akan berisi Boot ke Harddisk")
        return []
    files = [
        p for p in iso_dir.iterdir()
        if p.is_file() and p.suffix.lower() == ".iso" and p.stat().st_size > 0
        and "\n" not in p.name and "\r" not in p.name
    ]
    files.sort(key=lambda p: p.name.casefold())
    if files:
        names = ", ".join(p.name for p in files)
        log(f"Ditemukan {len(files)} berkas ISO di {iso_dir}: {names}")
    else:
        warn(f"Tidak ada berkas .iso di {iso_dir} - menu hanya akan berisi Boot ke Harddisk")
    return files

def ensure_memdisk(tftp_root: Path):
    """Salin MEMDISK ke akar TFTP proyek dari instalasi syslinux lokal.

    MEMDISK hanya diperlukan untuk entri ISO-ke-RAM lokal. Berkas ini
    disalin sekali dari paket syslinux host, lalu tetap berada di folder proyek ini.
    """
    dest = tftp_root / MEMDISK_NAME
    if dest.is_file() and dest.stat().st_size > 0:
        log(f"Memakai MEMDISK proyek yang sudah ada: {dest}")
        return dest
    for src in MEMDISK_CANDIDATES:
        if src.is_file() and src.stat().st_size > 0:
            shutil.copy2(src, dest)
            log(f"Menyalin MEMDISK dari {src} -> {dest}")
            return dest
    warn("MEMDISK tidak ditemukan secara lokal; entri ISO-ke-RAM tidak akan boot sampai memdisk disediakan di akar proyek")
    return None

def ensure_pxelinux_files(tftp_root: Path):
    """Salin PXELINUX + modul menunya dari instalasi syslinux lokal.

    Salinan yang sudah ada di proyek lebih diutamakan, sehingga loader kustom
    tidak pernah ditimpa. Hanya berkas yang hilang yang disalin. Semuanya tetap
    berada di dalam akar TFTP proyek.
    """
    missing = []
    for name in (PXELINUX_LOADER,) + PXELINUX_MODULES + (MEMDISK_NAME,):
        dest = tftp_root / name
        if dest.is_file() and dest.stat().st_size > 0:
            log(f"Memakai aset PXELINUX proyek yang sudah ada: {dest}")
            continue
        src = next((d / name for d in SYSLINUX_SEARCH_DIRS if (d / name).is_file()), None)
        if src is None:
            warn(f"{name} tidak ditemukan: salin dari instalasi syslinux ke {tftp_root}")
            missing.append(name)
            continue
        shutil.copy2(src, dest)
        log(f"Menyalin {src} -> {dest}")
    return missing


def copy_boot_assets_to_script_dir(tftp_root: Path):
    """Simpan salinan lokal proyek atas berkas yang benar-benar dipakai klien untuk boot."""
    sd = script_dir()
    names = (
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
    for name in names:
        src = tftp_root / name
        if not src.exists():
            warn(f"Tidak dapat menyalin {name}: tidak ditemukan di {tftp_root}")
            continue
        dst = sd / name
        try:
            if src.resolve() == dst.resolve():
                continue
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            log(f"Menyalin {name} ke direktori proyek: {dst}")
        except Exception as e:
            warn(f"Gagal menyalin {name} ke direktori proyek: {e}")
