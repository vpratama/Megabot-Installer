# Recovery data

This directory contains the material used by `../scripts/setup-peoplebot-guest.sh`.
`isolisting.py` serves these files over HTTP so the script can download them
when launched with `curl -fsSL .../setup-peoplebot-guest.sh | sudo bash`.

## Files

- `manifests/guest-packages.txt` — output of `apt-mark showmanual` on
  `peoplebot@192.168.1.108`.
- `manifests/guest-enabled-services.txt` — enabled systemd units on the guest.
- `payload/guest-payload.tar.gz` — saved configuration and custom files from
  the guest: `/usr/local`, `/opt/rosboard`, `/etc/skel`, selected `/etc`
  files, LXDE dotfiles, `/var/www/html`, and `/srv/megabot-pxe` boot files.

The restore script in `../scripts/` uses this **entire directory** as its
source when run from the bundle (`install.sh` passes options through to it):
it installs **all** packages from the manifest (bulk install, then a
per-package retry and final verification if the bulk transaction hits a
conflict), restores **every** entry of **every** archive found in `payload/`
(all top-level paths, hidden files, symlinks including broken ones, and every
home directory — `home/peoplebot` is remapped to `GUEST_USER` when changed),
enables **all** units from `guest-enabled-services.txt`, and copies the whole
directory to `/var/lib/peoplebot/recovery` on the guest. It is idempotent and
accepts `--recovery-dir`, `--packages`, `--services`, and `--payload` to
override each input; `--files-only` restores files without apt/network/services.

The large file `/srv/megabot-pxe/payload/megabot-full.squashfs` is excluded from
the archive itself. Copy it separately from the ISO/backup if the guest PXE
payload must be restored byte-for-byte; everything that *is* in the archive is
restored.

## Refresh from the live guest

```bash
ssh peoplebot@192.168.1.108 'apt-mark showmanual' \
  > manifests/guest-packages.txt

ssh peoplebot@192.168.1.108 \
  'echo <guest-password> | sudo -S -p "" tar -czf - \
    --exclude="srv/megabot-pxe/payload" --exclude="*.pyc" --exclude="__pycache__" \
    -C / etc/hostname etc/hosts etc/NetworkManager/NetworkManager.conf \
    etc/NetworkManager/system-connections etc/network/interfaces etc/modules \
    etc/exports etc/default/tftpd-hpa etc/caddy etc/rabbitmq etc/samba \
    etc/exim4 etc/mailname etc/aliases etc/default/exim4 etc/default/grub \
    etc/X11/Xwrapper.config etc/gtk-3.0 etc/plymouth \
    etc/systemd/system/megabot-install.service \
    etc/systemd/system/rosboard.service etc/systemd/system/roscore.service \
    etc/systemd/system/getty@tty1.service.d etc/skel usr/local \
    opt/rosboard var/www/html srv/megabot-pxe \
    home/peoplebot/.Xresources home/peoplebot/.bashrc home/peoplebot/.profile \
    home/peoplebot/.xinitrc home/peoplebot/.dmrc home/peoplebot/.face \
    home/peoplebot/.gtkrc-2.0 home/peoplebot/.icons home/peoplebot/.config \
    home/peoplebot/.local home/peoplebot/Desktop home/peoplebot/.ros \
    home/peoplebot/.xscreensaver 2>/dev/null' \
  > payload/guest-payload.tar.gz
```

Keep the payload and manifests in sync with the scripts when the live guest
changes.
