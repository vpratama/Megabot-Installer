#!/usr/bin/env bash
# POST-INSTALL script for the Peoplebot/Megabot guest at 192.168.1.108.
#
# Run this ONLY AFTER a fresh Debian netinstall has completed and you are logged
# in to the new system. It does not install Debian and does not create boot
# media; it only reinstalls the recorded package set and restores the saved
# configuration, scripts, services, desktop and web/PXE payloads from
# recovery/payload/guest-payload.tar.gz.
#
# Run over HTTP from a fresh Debian netinstall (URL comes from GUEST_BASE_URL
# in .env; isolisting.py injects the same settings into the served script):
#   curl -fsSL http://192.168.1.110:8085/setup-peoplebot-guest.sh | sudo bash
#
# Or run the local file (it re-execs with sudo when needed):
#   sudo ./scripts/setup-peoplebot-guest.sh
#   ./scripts/setup-peoplebot-guest.sh --iface enp0s3 --ip 192.168.1.108 \
#       --password 'peoplebot'
#   ./scripts/setup-peoplebot-guest.sh --skip-apt --no-start
#
# When piped from curl the recovery payload and package manifests are fetched
# from the same HTTP server automatically. Override with --base-url.

set -Eeuo pipefail
IFS=$'\n\t'

# With `curl ... | bash`, BASH_SOURCE[0] is not a real file, so there is no local
# bundle to read from. In that case the assets are downloaded instead.
if [[ -n "${BASH_SOURCE[0]:-}" && -f "${BASH_SOURCE[0]}" ]]; then
    SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
    REPO_DIR=$(cd -- "${SCRIPT_DIR}/.." && pwd)
else
    REPO_DIR=""
fi

# ── Configuration from .env ────────────────────────────────────────────────────
# Local runs read the bundle's .env directly. When the script is piped from
# curl, isolisting.py injects the same values as a preamble before this point.
if [[ -z "${GUEST_CONFIG_LOADED:-}" && -n "${REPO_DIR}" && -f "${REPO_DIR}/.env" ]]; then
    set -a
    # shellcheck disable=SC1091
    source "${REPO_DIR}/.env"
    set +a
fi

_env_bool() {
    case "${1:-}" in
        1|true|TRUE|yes|YES|on|ON) return 0 ;;
        *) return 1 ;;
    esac
}

PAYLOAD="${PAYLOAD:-${GUEST_PAYLOAD:-}}"
PKG_LIST="${PKG_LIST:-${GUEST_PACKAGES:-}}"
BASE_URL="${BASE_URL:-${PEOPLEBOT_BASE_URL:-${GUEST_BASE_URL:-http://192.168.1.110:8085}}}"
ASSET_DIR="${ASSET_DIR:-${GUEST_ASSET_DIR:-${TMPDIR:-/var/tmp}/peoplebot-guest-assets}}"

USER_NAME="${USER_NAME:-${GUEST_USER:-peoplebot}}"
USER_PASSWORD="${USER_PASSWORD:-${GUEST_PASSWORD:-peoplebot}}"
HOST_NAME="${HOST_NAME:-${GUEST_HOSTNAME:-megabot}}"
DOMAIN="${DOMAIN:-${GUEST_DOMAIN:-megabot-peoplebot.tech}}"
IFACE="${IFACE:-${GUEST_IFACE:-enp0s3}}"
IP_ADDR="${IP_ADDR:-${GUEST_IP:-192.168.1.108}}"
GATEWAY="${GATEWAY:-${GUEST_GATEWAY:-192.168.1.1}}"
DNS_SERVERS="${DNS_SERVERS:-${GUEST_DNS:-192.168.1.1;1.1.1.1;}}"

if _env_bool "${SKIP_APT:-${GUEST_SKIP_APT:-false}}"; then SKIP_APT=1; else SKIP_APT=0; fi
if _env_bool "${SKIP_NETWORK:-${GUEST_SKIP_NETWORK:-false}}"; then SKIP_NETWORK=1; else SKIP_NETWORK=0; fi
if _env_bool "${START_SERVICES:-${GUEST_START_SERVICES:-true}}"; then START_SERVICES=1; else START_SERVICES=0; fi
if _env_bool "${FORCE_ARCH:-${GUEST_FORCE_ARCH:-false}}"; then FORCE_ARCH=1; else FORCE_ARCH=0; fi
if _env_bool "${APT_ADD_REPOS:-${GUEST_APT_ADD_REPOS:-true}}"; then APT_ADD_REPOS=1; else APT_ADD_REPOS=0; fi
if _env_bool "${APT_UPGRADE:-${GUEST_APT_UPGRADE:-true}}"; then APT_UPGRADE=1; else APT_UPGRADE=0; fi
if _env_bool "${RESCUEZILLA_REPO:-${GUEST_RESCUEZILLA_REPO:-true}}"; then RESCUEZILLA_REPO=1; else RESCUEZILLA_REPO=0; fi
RESCUEZILLA_DEB_URL="${RESCUEZILLA_DEB_URL:-${GUEST_RESCUEZILLA_DEB_URL:-https://github.com/rescuezilla/rescuezilla/releases/download/2.6.2/rescuezilla_2.6.2-1_all.deb}}"

# When launched from the bundle, use the whole recovery/ directory as the
# source. Over HTTP (curl | bash) there is no local directory, so the script
# falls back to downloading the individual assets as before.
RECOVERY_DIR="${RECOVERY_DIR:-${GUEST_RECOVERY_DIR:-}}"
if [[ -z "${RECOVERY_DIR}" && -n "${REPO_DIR}" && -d "${REPO_DIR}/recovery" ]]; then
    RECOVERY_DIR="${REPO_DIR}/recovery"
fi
FILES_ONLY=0

log()  { printf '\033[1;32m[guest]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[guest]\033[0m WARNING: %s\n' "$*" >&2; }
die()  { printf '\033[1;31m[guest]\033[0m ERROR: %s\n' "$*" >&2; exit 1; }

usage() {
    cat <<EOF
Usage: setup-peoplebot-guest.sh [options]

POST-INSTALL ONLY. Run after a fresh Debian netinstall has completed. This
script does not install Debian or create boot media.

Defaults shown below come from .env (or the injection sent by isolisting.py).

Online usage (recommended):
  curl -fsSL ${BASE_URL}/setup-peoplebot-guest.sh | sudo bash

Options:
  --iface IFACE       Network interface (default: ${IFACE})
  --ip ADDRESS        Static guest IP (default: ${IP_ADDR})
  --gateway ADDRESS   Router/gateway (default: ${GATEWAY})
  --dns LIST          DNS servers, ';' or ',' separated
                      (default: ${DNS_SERVERS})
  --hostname NAME     Hostname (default: ${HOST_NAME})
  --domain NAME       DNS search domain (default: ${DOMAIN})
  --user NAME         Login user (default: ${USER_NAME})
  --password PASS     Password for that user (default: ${USER_PASSWORD})
  --base-url URL      HTTP base for recovery assets when run via curl
                      (default: ${BASE_URL})
  --payload PATH      Use a local recovery payload archive instead of download
  --packages PATH     Use a local package manifest instead of download
  --services PATH     Use a local enabled-services manifest instead of download
  --recovery-dir PATH Use every file under a local recovery/ directory
                      (default: <bundle>/recovery when run from the bundle)
  --files-only        Restore files from recovery/ only; skip apt, network
                      and services (works on non-Debian hosts too)
  --skip-apt          Do not install packages
  --skip-repos        Do not add Debian/external APT repositories
  --no-upgrade        Skip 'apt-get upgrade' before installing packages
  --skip-network      Do not change network configuration
  --no-start          Install/enable services but do not start them now
  --force-arch        Continue even if this is not an i386 installation
  -h, --help          Show this help

The original guest is Debian 12 i386. A fresh i386 netinstall is strongly
recommended; use --force-arch only if you know the package set is available.
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --iface)        IFACE=$2; shift 2 ;;
        --ip)           IP_ADDR=$2; shift 2 ;;
        --gateway)      GATEWAY=$2; shift 2 ;;
        --dns)          DNS_SERVERS=$2; shift 2 ;;
        --hostname)     HOST_NAME=$2; shift 2 ;;
        --domain)       DOMAIN=$2; shift 2 ;;
        --user)         USER_NAME=$2; shift 2 ;;
        --password)     USER_PASSWORD=$2; shift 2 ;;
        --payload)      PAYLOAD=$2; shift 2 ;;
        --packages)     PKG_LIST=$2; shift 2 ;;
        --services)     SERVICES_LIST=$2; shift 2 ;;
        --recovery-dir) RECOVERY_DIR=$2; shift 2 ;;
        --files-only)   FILES_ONLY=1; SKIP_APT=1; SKIP_NETWORK=1; START_SERVICES=0; shift ;;
        --base-url)     BASE_URL=$2; shift 2 ;;
        --skip-apt)     SKIP_APT=1; shift ;;
        --skip-repos)   APT_ADD_REPOS=0; shift ;;
        --no-upgrade)   APT_UPGRADE=0; shift ;;
        --skip-network) SKIP_NETWORK=1; shift ;;
        --no-start)     START_SERVICES=0; shift ;;
        --force-arch)   FORCE_ARCH=1; shift ;;
        -h|--help)      usage; exit 0 ;;
        *) die "Unknown option: $1 (use --help)" ;;
    esac
done

BASE_URL="${BASE_URL%/}"

if [[ ${EUID:-$(id -u)} -ne 0 ]]; then
    command -v sudo >/dev/null 2>&1 || die "Run as root or install sudo."
    if [[ -z "${REPO_DIR}" ]]; then
        die "Running from stdin. Use: curl -fsSL ${BASE_URL}/setup-peoplebot-guest.sh | sudo bash"
    fi
    exec sudo -p 'sudo password for %u: ' "$0" "$@"
fi

# ---------------------------------------------------------------------------
# 0. Locate or download the recovery assets
# ---------------------------------------------------------------------------
# Local bundle files win; otherwise fetch them from the PXE host that served
# this script. This is what makes `curl | bash` work on a clean netinstall.
mkdir -p "${ASSET_DIR}"

fetch_asset() {
    local rel="$1" url_path="$2" dest="$3"
    if [[ -n "${REPO_DIR}" && -f "${REPO_DIR}/${rel}" ]]; then
        cp -f "${REPO_DIR}/${rel}" "${dest}"
        log "Using local asset: ${rel}"
        return
    fi
    log "Downloading ${url_path} from ${BASE_URL}"
    if command -v curl >/dev/null 2>&1; then
        curl -fL --retry 3 -o "${dest}" "${BASE_URL}${url_path}"
    elif command -v wget >/dev/null 2>&1; then
        wget -q -O "${dest}" "${BASE_URL}${url_path}"
    else
        die "Need curl or wget to download ${url_path} from ${BASE_URL}"
    fi
}

SERVICES_LIST="${SERVICES_LIST:-${GUEST_SERVICES:-}}"
PAYLOADS=()

if [[ -n "${RECOVERY_DIR}" && -d "${RECOVERY_DIR}" ]]; then
    log "Using complete recovery directory: ${RECOVERY_DIR}"

    # Use every manifest and every payload archive found under recovery/.
    if [[ -z "${PKG_LIST}" && -s "${RECOVERY_DIR}/manifests/guest-packages.txt" ]]; then
        PKG_LIST="${RECOVERY_DIR}/manifests/guest-packages.txt"
    fi
    if [[ -z "${SERVICES_LIST}" && -s "${RECOVERY_DIR}/manifests/guest-enabled-services.txt" ]]; then
        SERVICES_LIST="${RECOVERY_DIR}/manifests/guest-enabled-services.txt"
    fi
    if [[ -n "${PAYLOAD}" ]]; then
        PAYLOADS+=("${PAYLOAD}")
    else
        mapfile -t PAYLOADS < <(find "${RECOVERY_DIR}/payload" -maxdepth 1 -type f \
            \( -name '*.tar.gz' -o -name '*.tgz' -o -name '*.tar.xz' \
               -o -name '*.tar.bz2' -o -name '*.tar' \) 2>/dev/null | sort)
    fi

    # Keep the whole recovery directory on the guest as well, so README, extra
    # manifests and any archive added later are never left behind.
    RECOVERY_COPY_DIR="${RECOVERY_COPY_DIR:-/var/lib/peoplebot/recovery}"
    mkdir -p "${RECOVERY_COPY_DIR}"
    cp -a "${RECOVERY_DIR}/." "${RECOVERY_COPY_DIR}/"
    log "Copied entire recovery/ tree to ${RECOVERY_COPY_DIR}"
else
    # No local recovery directory (curl | bash): fetch the individual assets.
    if [[ -z "${PAYLOAD}" ]]; then
        PAYLOAD="${ASSET_DIR}/guest-payload.tar.gz"
        fetch_asset "recovery/payload/guest-payload.tar.gz" \
            "/recovery/payload/guest-payload.tar.gz" "${PAYLOAD}"
    fi
    if [[ -z "${PKG_LIST}" ]]; then
        PKG_LIST="${ASSET_DIR}/guest-packages.txt"
        fetch_asset "recovery/manifests/guest-packages.txt" \
            "/recovery/manifests/guest-packages.txt" "${PKG_LIST}"
    fi
    if [[ -z "${SERVICES_LIST}" ]]; then
        SERVICES_LIST="${ASSET_DIR}/guest-enabled-services.txt"
        fetch_asset "recovery/manifests/guest-enabled-services.txt" \
            "/recovery/manifests/guest-enabled-services.txt" "${SERVICES_LIST}" || \
            warn "Service manifest unavailable; using the built-in service list"
    fi
    PAYLOADS+=("${PAYLOAD}")
fi

# Ignore an error page that an HTTP server may have written into the file.
if [[ -s "${SERVICES_LIST}" ]] && \
        grep -qE '^[a-zA-Z0-9_.@\-]+\.(service|socket|timer|target|path|mount)$' "${SERVICES_LIST}"; then
    :
else
    warn "Service manifest is empty or invalid; using the built-in service list"
    SERVICES_LIST=""
fi

[[ ${#PAYLOADS[@]} -gt 0 ]] || die "No recovery payload found under ${RECOVERY_DIR:-${ASSET_DIR}}"
for payload_file in "${PAYLOADS[@]}"; do
    [[ -s "${payload_file}" ]] || die "Missing or empty recovery payload: ${payload_file}"
done
if [[ ${SKIP_APT} -eq 0 && ! -s "${PKG_LIST}" ]]; then
    die "Missing or empty package manifest: ${PKG_LIST}"
fi
if [[ ${FILES_ONLY} -eq 0 && ! -r /etc/debian_version ]]; then
    die "This script targets Debian. Use --files-only to restore recovery files only."
fi
if [[ ${FILES_ONLY} -eq 1 && ! -r /etc/debian_version ]]; then
    warn "Non-Debian host: restoring recovery files only (--files-only)"
fi

if [[ ${FILES_ONLY} -eq 0 ]]; then
    ARCH=$(dpkg --print-architecture)
    if [[ "${ARCH}" != "i386" && ${FORCE_ARCH} -eq 0 ]]; then
        die "Original guest is i386 but this system is ${ARCH}. Reinstall with Debian i386 or use --force-arch."
    fi
fi

DNS_NM=${DNS_SERVERS//,/;}
[[ "${DNS_NM}" == *';'* ]] || DNS_NM="${DNS_NM};"
DNS_SPACES=${DNS_NM//;/ }

log "Restoring guest : ${USER_NAME}@${IP_ADDR} (${IFACE})"
log "Hostname/domain : ${HOST_NAME}.${DOMAIN}"
log "DNS servers     : ${DNS_NM}"
log "Payload         : ${PAYLOADS[*]}"

# ---------------------------------------------------------------------------
# 1. APT repositories, update, upgrade, then install packages
# ---------------------------------------------------------------------------
# Download a key with retries and multiple URL fallbacks. Returns 0 on success.
fetch_key() {
    local dest="$1"; shift
    local url
    rm -f "${dest}"
    for url in "$@"; do
        [[ -z "${url}" ]] && continue
        log "  Fetching key: ${url}"
        if curl -fsSL --retry 3 --retry-delay 2 --connect-timeout 15 \
                -o "${dest}" "${url}" 2>/dev/null && [[ -s "${dest}" ]]; then
            return 0
        fi
        if command -v wget >/dev/null 2>&1; then
            if wget -q --tries=3 --timeout=15 -O "${dest}" "${url}" 2>/dev/null && [[ -s "${dest}" ]]; then
                return 0
            fi
        fi
    done
    return 1
}

# Verify that a deb line's package index is really reachable. A repository
# returning 404 must never be written to sources.list.d because it would make
# every `apt-get update` fail for the whole guest.
deb_line_reachable() {
    local line="$1" cleaned url dist probe
    cleaned="${line#deb }"
    if [[ "${cleaned:0:1}" == "[" ]]; then
        cleaned="${cleaned#*] }"
    fi
    url=$(awk '{print $1}' <<<"${cleaned}")
    dist=$(awk '{print $2}' <<<"${cleaned}")
    [[ -z "${url}" || -z "${dist}" ]] && return 1
    for probe in \
        "${url}/dists/${dist}/Release" \
        "${url}/dists/${dist}/InRelease" \
        "${url}/dists/${dist}/Packages.gz" \
        "${url}/Release"; do
        if curl -fsS --connect-timeout 8 --max-time 15 -o /dev/null "${probe}" 2>/dev/null; then
            return 0
        fi
    done
    return 1
}

# Add an external APT repo only when BOTH its index and its signing key are
# available. Broken repos are skipped instead of breaking apt-get update.
add_external_repo() {
    local name="$1" line_signed="$2" key="$3"; shift 3
    local repo_file="/etc/apt/sources.list.d/${name}.list"
    local line="${line_signed/\@KEY\@/${key}}"

    if ! deb_line_reachable "${line}"; then
        warn "  ${name}: repository index not reachable; skipping"
        rm -f "${repo_file}"
        return 1
    fi
    if ! fetch_key "${key}" "$@"; then
        warn "  ${name}: signing key could not be downloaded; skipping"
        rm -f "${repo_file}"
        return 1
    fi
    # De-armor ASCII keys when needed.
    if head -c 200 "${key}" 2>/dev/null | grep -q 'BEGIN PGP PUBLIC KEY'; then
        gpg --dearmor < "${key}" > "${key}.dearmored" 2>/dev/null && mv "${key}.dearmored" "${key}" || true
    fi
    chmod 0644 "${key}"
    printf '%s\n' "${line}" > "${repo_file}"
    log "  Added ${name} repository: ${line}"
    return 0
}

# Rescuezilla has no apt repository, but its GitHub releases publish an
# official Architecture: all .deb. Build a small local flat APT repo from it
# so `rescuezilla` becomes a normal apt-installable package on i386 bookworm.
# No signing key is needed because the repo is a local file: URL.
setup_rescuezilla_repo() {
    local repo_dir="${RESCUEZILLA_REPO_DIR:-/var/cache/peoplebot-local-repo}"
    local list_file=/etc/apt/sources.list.d/rescuezilla-local.list
    local deb_name="${RESCUEZILLA_DEB_URL##*/}"
    local deb_file="${repo_dir}/${deb_name}"

    log "Building local APT repo for rescuezilla from ${RESCUEZILLA_DEB_URL}..."
    mkdir -p "${repo_dir}"

    local downloaded=0
    rm -f "${deb_file}"
    if curl -fsSL --retry 3 --retry-delay 2 --connect-timeout 15 \
            -o "${deb_file}" "${RESCUEZILLA_DEB_URL}" 2>/dev/null && [[ -s "${deb_file}" ]]; then
        downloaded=1
    elif command -v wget >/dev/null 2>&1 && \
            wget -q --tries=3 --timeout=15 -O "${deb_file}" "${RESCUEZILLA_DEB_URL}" 2>/dev/null && \
            [[ -s "${deb_file}" ]]; then
        downloaded=1
    fi
    if [[ ${downloaded} -eq 0 ]]; then
        warn "  Could not download rescuezilla .deb; skipping local repo"
        rm -f "${list_file}"
        return 1
    fi

    # Generate the flat repo index manually: dpkg-scanpackages comes from
    # dpkg-dev, which is not guaranteed on a minimal netinstall.
    local pkg ver arch maint depends desc size sha
    pkg=$(dpkg-deb -f "${deb_file}" Package)
    ver=$(dpkg-deb -f "${deb_file}" Version)
    arch=$(dpkg-deb -f "${deb_file}" Architecture)
    maint=$(dpkg-deb -f "${deb_file}" Maintainer)
    depends=$(dpkg-deb -f "${deb_file}" Depends)
    desc=$(dpkg-deb -f "${deb_file}" Description)
    size=$(stat -c%s "${deb_file}")
    sha=$(sha256sum "${deb_file}" | awk '{print $1}')
    {
        printf 'Package: %s\n' "${pkg}"
        printf 'Version: %s\n' "${ver}"
        printf 'Architecture: %s\n' "${arch}"
        printf 'Maintainer: %s\n' "${maint}"
        printf 'Depends: %s\n' "${depends}"
        printf 'Description: %s\n' "${desc}"
        printf 'Filename: %s\n' "${deb_name}"
        printf 'Size: %s\n' "${size}"
        printf 'SHA256: %s\n\n' "${sha}"
    } > "${repo_dir}/Packages"
    gzip -c "${repo_dir}/Packages" > "${repo_dir}/Packages.gz"

    printf 'deb [trusted=yes] file:%s ./\n' "${repo_dir}" > "${list_file}"
    log "  Local rescuezilla repo ready: ${pkg} ${ver} (${arch})"
}

setup_apt_repositories() {
    log "Adding Debian 12 (bookworm) APT repositories (all components)..."
    local sources=/etc/apt/sources.list
    [[ -f "${sources}" ]] && cp -f "${sources}" "${sources}.peoplebot-bak"

    # Debian bookworm: main + contrib + non-free + non-free-firmware, plus
    # updates, security and backports so every package in the manifest can be
    # resolved on i386.
    cat > "${sources}" <<'EOF'
deb http://deb.debian.org/debian bookworm main contrib non-free non-free-firmware
deb http://deb.debian.org/debian bookworm-updates main contrib non-free non-free-firmware
deb http://security.debian.org/debian-security bookworm-security main contrib non-free non-free-firmware
deb http://deb.debian.org/debian bookworm-backports main contrib non-free non-free-firmware
EOF

    local keydir=/etc/apt/keyrings
    mkdir -p "${keydir}" /etc/apt/sources.list.d

    # ── ROS for Debian bookworm ─────────────────────────────────────────────
    # /ros/ubuntu has NO bookworm suite (ROS 1 is Ubuntu-only) -> 404.
    # /ros2/ubuntu DOES publish a "bookworm" suite with i386 packages (its
    # Release file is labelled "ROS bookworm Debian Repository"), so this is
    # the correct endpoint for Debian 12 despite the path name.
    # Valid key: ros.asc on GitHub raw. ros2.key is unavailable and
    # packages.ros.org/ros.key has an SSL hostname mismatch.
    add_external_repo "ros2" \
        "deb [signed-by=@KEY@ arch=amd64,i386] http://packages.ros.org/ros2/ubuntu bookworm main" \
        "${keydir}/ros.gpg" \
        "https://raw.githubusercontent.com/ros/rosdistro/master/ros.asc" \
        "https://packages.ros.org/ros.key"

    # ── Caddy (Cloudsmith) ─────────────────────────────────────────────────
    # pkg.cloudsmith.io does not resolve; the official endpoint is
    # dl.cloudsmith.io (confirmed by debian.deb.txt from Cloudsmith itself).
    # NOTE: this repo publishes no i386 binary packages, but Debian bookworm
    # main already provides caddy 2.6.2 for i386, so the manifest still works.
    add_external_repo "caddy" \
        "deb [signed-by=@KEY@ arch=amd64,i386] https://dl.cloudsmith.io/public/caddy/stable/deb/debian any-version main" \
        "${keydir}/caddy.gpg" \
        "https://dl.cloudsmith.io/public/caddy/stable/gpg.key"

    # ── Clonezilla / Rescuezilla ────────────────────────────────────────────
    # There is NO apt repository at clonezilla.org/clonezilla-live/apt
    # (both Release and the signing key return 404). Do not add a dead repo:
    # it would produce an Err: line on every `apt-get update`.
    #   * clonezilla  -> available in Debian bookworm main (Architecture: all,
    #                   version 5.3.17-2), so it installs from the repo above.
    #   * rescuezilla -> installed from its own local repo built below from
    #                   the official .deb published on GitHub releases.
    if [[ ${RESCUEZILLA_REPO} -eq 1 ]]; then
        setup_rescuezilla_repo
    else
        log "  Skipping local rescuezilla repo"
    fi
    # Force-install the Debian archive keyring so signed Debian repos never
    # fail even on a minimal netinstall that omitted it.
    apt-get install -y --no-install-recommends debian-archive-keyring >/dev/null 2>&1 || true

    # Flathub remote for Flatpak applications.
    command -v flatpak >/dev/null 2>&1 && flatpak remote-add --if-not-exists flathub \
        https://flathub.org/repo/flathub.flatpakrepo >/dev/null 2>&1 || true

    log "APT repositories configured."
}

if [[ ${SKIP_APT} -eq 0 ]]; then
    export DEBIAN_FRONTEND=noninteractive
    export APT_LISTCHANGES_FRONTEND=none

    if [[ ${APT_ADD_REPOS} -eq 1 ]]; then
        setup_apt_repositories
    else
        log "Skipping APT repository setup (--skip-repos)"
    fi

    log "Updating APT package index..."
    update_ok=0
    update_log=$(mktemp)
    for attempt in 1 2 3; do
        apt-get update > "${update_log}" 2>&1
        rc=$?
        cat "${update_log}"
        if [[ ${rc} -eq 0 ]] && ! grep -q '^Err:' "${update_log}"; then
            update_ok=1
            break
        fi
        warn "  apt-get update attempt ${attempt} failed; retrying..."
        sleep 3
    done
    if [[ ${update_ok} -eq 0 ]]; then
        # Last resort: an external repo is still broken. Disable them all so
        # the Debian repos work and the remaining packages can still install.
        warn "apt-get update still failing; disabling external repos and retrying"
        for repo_file in /etc/apt/sources.list.d/*.list; do
            [[ -f "${repo_file}" ]] || continue
            mv -f "${repo_file}" "${repo_file}.disabled"
        done
        apt-get update || warn "apt-get update still reports errors; continuing with available index"
    fi
    rm -f "${update_log}"

    if [[ ${APT_UPGRADE} -eq 1 ]]; then
        log "Upgrading installed packages..."
        apt-get -y dist-upgrade || apt-get -y upgrade || warn "apt upgrade failed; continuing"
    else
        log "Skipping apt-get upgrade (--no-upgrade)"
    fi

    mapfile -t ALL_PACKAGES < <(grep -vE '^[[:space:]]*(#|$)' "${PKG_LIST}")
    log "Installing ALL ${#ALL_PACKAGES[@]} recorded packages..."

    debconf-set-selections <<EOF || true
exim4-config exim4/domains string ${DOMAIN}
exim4-config exim4/dns_question string Local delivery only
exim4-config exim4/deliver_style_question string local delivery only; not on a network
EOF

    package_installed() {
        dpkg-query -W -f='${Status}' "$1" 2>/dev/null | grep -q 'install ok installed'
    }
    install_one() {
        apt-get install -y --no-install-recommends \
            -o Dpkg::Options::=--force-confdef \
            -o Dpkg::Options::=--force-confold \
            "$@"
    }

    # First attempt: install the whole recorded set in one transaction.
    if install_one "${ALL_PACKAGES[@]}"; then
        log "Bulk install succeeded for all ${#ALL_PACKAGES[@]} packages."
    else
        # A single conflict must not stop the whole restore. Repair any
        # half-configured packages, then install every remaining package
        # individually so the maximum possible set is restored.
        warn "Bulk install reported errors; repairing and retrying package by package"
        apt-get -y -f install >/dev/null 2>&1 || true
        for pkg in "${ALL_PACKAGES[@]}"; do
            package_installed "${pkg}" && continue
            install_one "${pkg}" || warn "  Could not install: ${pkg}"
        done
    fi

    # Final verification: report anything that is genuinely still missing.
    MISSING_PACKAGES=()
    for pkg in "${ALL_PACKAGES[@]}"; do
        package_installed "${pkg}" || MISSING_PACKAGES+=("${pkg}")
    done
    if [[ ${#MISSING_PACKAGES[@]} -gt 0 ]]; then
        warn "${#MISSING_PACKAGES[@]} package(s) still not installed: ${MISSING_PACKAGES[*]}"
    else
        log "Verified: all ${#ALL_PACKAGES[@]} packages are installed."
    fi
else
    log "Skipping package installation (--skip-apt)"
fi

# ---------------------------------------------------------------------------
# 2. User account and sudo
# ---------------------------------------------------------------------------
log "Creating/configuring user ${USER_NAME}..."
if ! id -u "${USER_NAME}" >/dev/null 2>&1; then
    useradd --create-home --shell /bin/bash "${USER_NAME}"
fi
printf '%s:%s\n' "${USER_NAME}" "${USER_PASSWORD}" | chpasswd
for group in sudo cdrom floppy audio dip video plugdev users netdev bluetooth; do
    if getent group "${group}" >/dev/null 2>&1; then
        usermod -aG "${group}" "${USER_NAME}" 2>/dev/null || true
    fi
done

# ---------------------------------------------------------------------------
# 3. Hostname, hosts and network
# ---------------------------------------------------------------------------
if command -v hostnamectl >/dev/null 2>&1; then
    hostnamectl set-hostname "${HOST_NAME}"
else
    printf '%s\n' "${HOST_NAME}" > /etc/hostname
fi

cat > /etc/hosts <<EOF
127.0.0.1       localhost
::1             localhost ip6-localhost ip6-loopback
ff02::1         ip6-allnodes
ff02::2         ip6-allrouters
127.0.1.1       ${HOST_NAME}.${DOMAIN} ${HOST_NAME}
EOF

if [[ ${SKIP_NETWORK} -eq 0 ]]; then
    CONN=/etc/NetworkManager/system-connections/Wired.nmconnection
    if [[ -f "${CONN}" ]] && command -v nmcli >/dev/null 2>&1; then
        log "Configuring NetworkManager connection Wired..."
        sed -i \
            -e "s|^interface-name=.*|interface-name=${IFACE}|" \
            -e "s|^address1=.*|address1=${IP_ADDR}/24,${GATEWAY}|" \
            -e "s|^dns=.*|dns=${DNS_NM}|" \
            -e "s|^dns-search=.*|dns-search=${DOMAIN}|" \
            "${CONN}"
        chmod 0600 "${CONN}"
        systemctl enable --now NetworkManager.service >/dev/null 2>&1 || true
        nmcli con reload >/dev/null 2>&1 || true
        nmcli con up Wired >/dev/null 2>&1 || warn "Could not bring up Wired now."
    else
        warn "NetworkManager profile not found; writing /etc/network/interfaces.d."
        mkdir -p /etc/network/interfaces.d
        grep -q '^source-directory /etc/network/interfaces.d' /etc/network/interfaces 2>/dev/null || \
            printf '\nsource-directory /etc/network/interfaces.d\n' >> /etc/network/interfaces
        cat > /etc/network/interfaces.d/peoplebot-guest <<EOF
auto ${IFACE}
iface ${IFACE} inet static
    address ${IP_ADDR}
    netmask 255.255.255.0
    gateway ${GATEWAY}
    dns-nameservers ${DNS_SPACES}
    dns-search ${DOMAIN}
EOF
        ifdown "${IFACE}" >/dev/null 2>&1 || true
        ifup "${IFACE}" >/dev/null 2>&1 || true
    fi
else
    log "Skipping network configuration (--skip-network)"
fi

# ---------------------------------------------------------------------------
# 4. Restore saved configuration, scripts and payloads
# ---------------------------------------------------------------------------
# /tmp is often a small tmpfs; the payload expands to ~1.5 GB, so unpack it on
# the persistent filesystem instead.
RESTORE_TMP=$(mktemp -d "${TMPDIR:-/var/tmp}/peoplebot-restore.XXXXXX")
cleanup_restore_tmp() {
    # Archived directories may be read-only (ISO-derived trees); make the
    # temporary tree writable before removing it.
    chmod -R u+rwX "${RESTORE_TMP}" 2>/dev/null || true
    rm -rf "${RESTORE_TMP}"
}
trap cleanup_restore_tmp EXIT

# Restore EVERYTHING in an archive, not a curated subset. dotglob makes the
# glob include hidden top-level entries, nullglob avoids a literal `*` when the
# archive is empty, and `-L` keeps broken symlinks from being skipped.
restore_payload_tree() {
    local src="$1"
    shopt -s dotglob nullglob
    restored_paths=()
    for entry in "${src}"/*; do
        name=$(basename "${entry}")
        case "${name}" in
            .|..) continue ;;
            etc)
                cp -a "${entry}/." /etc/
                ;;
            home)
                # Copy every captured home directory, then map the original
                # peoplebot home to the configured username if it was changed.
                mkdir -p /home
                cp -a "${entry}/." /home/
                if [[ "${USER_NAME}" != "peoplebot" && -d /home/peoplebot ]]; then
                    rm -rf "/home/${USER_NAME}"
                    mv /home/peoplebot "/home/${USER_NAME}"
                fi
                ;;
            *)
                dest="/${name}"
                if [[ -d "${entry}" && ! -L "${entry}" ]]; then
                    mkdir -p "${dest}"
                    cp -a "${entry}/." "${dest}/"
                else
                    mkdir -p "$(dirname "${dest}")"
                    cp -a "${entry}" "${dest}"
                fi
                ;;
        esac
        restored_paths+=("${name}")
    done
    shopt -u dotglob nullglob

    local count
    count=$(find "${src}" -type f | wc -l)
    log "Restored ALL ${count} files from $(basename "${src}"): ${restored_paths[*]}"
}

# Every archive discovered under recovery/payload/ is restored, in sorted
# order. `tar -xf` auto-detects gzip, xz, bzip2 and plain tar archives.
for i in "${!PAYLOADS[@]}"; do
    payload_file="${PAYLOADS[$i]}"
    log "Extracting recovery payload $((i + 1))/${#PAYLOADS[@]}: $(basename "${payload_file}")..."
    payload_dir="${RESTORE_TMP}/payload-$((i + 1))"
    mkdir -p "${payload_dir}"
    tar -xf "${payload_file}" -C "${payload_dir}"
    restore_payload_tree "${payload_dir}"
done

chown -R "${USER_NAME}:${USER_NAME}" "/home/${USER_NAME}"
chmod 0700 "/home/${USER_NAME}"

# Make sure the installer and helper scripts are executable.
find /usr/local/bin -maxdepth 1 -type f -name 'megabot-*' -exec chmod 0755 {} + 2>/dev/null || true
[[ -f /usr/local/bin/clonezilla ]] && chmod 0755 /usr/local/bin/clonezilla || true

# The payload contains the original profile, but keep the chosen identity.
cat > /etc/hosts <<EOF
127.0.0.1       localhost
::1             localhost ip6-localhost ip6-loopback
ff02::1         ip6-allnodes
ff02::2         ip6-allrouters
127.0.1.1       ${HOST_NAME}.${DOMAIN} ${HOST_NAME}
EOF

# SSH settings from the original guest.
mkdir -p /etc/ssh/sshd_config.d
cat > /etc/ssh/sshd_config.d/99-peoplebot.conf <<'EOF'
KbdInteractiveAuthentication no
X11Forwarding yes
PrintMotd no
AcceptEnv LANG LC_*
EOF

# Re-apply network values in case the payload restored the original profile.
CONN=/etc/NetworkManager/system-connections/Wired.nmconnection
if [[ -f "${CONN}" ]]; then
    sed -i \
        -e "s|^interface-name=.*|interface-name=${IFACE}|" \
        -e "s|^address1=.*|address1=${IP_ADDR}/24,${GATEWAY}|" \
        -e "s|^dns=.*|dns=${DNS_NM}|" \
        -e "s|^dns-search=.*|dns-search=${DOMAIN}|" \
        "${CONN}"
    chmod 0600 "${CONN}"
fi

# ---------------------------------------------------------------------------
# 5. Services
# ---------------------------------------------------------------------------
if [[ ${FILES_ONLY} -eq 1 ]]; then
    log "Skipping services (--files-only)"
else
    log "Enabling restored services..."
    mkdir -p /srv/megabot-pxe /home/"${USER_NAME}"/.ros/log
    chown -R "${USER_NAME}:${USER_NAME}" /home/"${USER_NAME}"/.ros

    # Enable the complete recorded set. Fall back to the essential built-in set
    # only when the service manifest could not be fetched.
    if [[ -n "${SERVICES_LIST}" ]]; then
        mapfile -t SERVICES < <(grep -E '^[a-zA-Z0-9_.@\-]+\.(service|socket|timer|target|path|mount)$' "${SERVICES_LIST}")
        log "Enabling all ${#SERVICES[@]} units from the service manifest..."
    else
        SERVICES=(
            ssh.service cron.service rpcbind.service nfs-server.service
            nfs-client.target tftpd-hpa.service caddy.service
            rabbitmq-server.service roscore.service rosboard.service
            megabot-install.service getty@tty1.service cockpit.socket
        )
        warn "Service manifest not found; using ${#SERVICES[@]} built-in units"
    fi

    systemctl daemon-reload
    for unit in "${SERVICES[@]}"; do
        systemctl enable "${unit}" >/dev/null 2>&1 || warn "Could not enable ${unit}"
    done

    if command -v update-grub >/dev/null 2>&1; then
        update-grub >/dev/null 2>&1 || true
    fi
    exportfs -ra >/dev/null 2>&1 || true

    if [[ ${START_SERVICES} -eq 1 ]]; then
        log "Starting restored services..."
        for unit in "${SERVICES[@]}"; do
            # Template units such as getty@.service need an instance to start;
            # concrete instances such as getty@tty1.service are still started.
            [[ "${unit}" == *'@.'* ]] && continue
            systemctl start "${unit}" >/dev/null 2>&1 || true
        done
    else
        log "Services enabled but not started (--no-start)"
    fi
fi

# ---------------------------------------------------------------------------
# 6. Verification summary
# ---------------------------------------------------------------------------
log "Verification:"
printf '  user         : %s\n' "$(id "${USER_NAME}" 2>/dev/null || echo missing)"
printf '  address      : %s\n' "$(ip -4 -o addr show dev "${IFACE}" 2>/dev/null | awk '{print $4}' || echo 'not configured')"
printf '  hostname     : %s\n' "$(hostname)"
for unit in ssh caddy rabbitmq-server roscore rosboard nfs-server tftpd-hpa; do
    printf '  %-13s: %s\n' "${unit}" "$(systemctl is-active "${unit}.service" 2>/dev/null || echo inactive)"
done
printf '  desktop      : %s\n' "$(ls /home/"${USER_NAME}"/Desktop 2>/dev/null | tr '\n' ' ' || true)"
printf '  web root     : %s\n' "$(ls /var/www/html/index.html 2>/dev/null || echo missing)"
printf '  PXE files    : %s\n' "$(find /srv/megabot-pxe -maxdepth 1 -type f 2>/dev/null | wc -l)"

log "Done. The next boot should auto-login ${USER_NAME} on tty1 and start LXDE."
