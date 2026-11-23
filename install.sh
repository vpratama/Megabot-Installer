#!/usr/bin/env bash
# Local launcher for the post-install guest recovery script.
#
# Preferred online usage from a fresh Debian netinstall:
#   curl -fsSL http://192.168.1.110:8085/setup-peoplebot-guest.sh | sudo bash
#
# All settings come from the .env file in this directory.

set -Eeuo pipefail

ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)

# Load the same .env the server and guest script use. CLI options still win.
if [[ -f "${ROOT}/.env" ]]; then
    set -a
    # shellcheck disable=SC1091
    source "${ROOT}/.env"
    set +a
fi

GUEST_SCRIPT="${ROOT}/${PXE_GUEST_SETUP_SCRIPT:-scripts/setup-peoplebot-guest.sh}"
BASE_URL="${GUEST_BASE_URL:-http://192.168.1.110:8085}"

usage() {
    cat <<EOF
Megabot Installer - post-install guest setup

Usage:
  ./install.sh [options...]   Run ${PXE_GUEST_SETUP_SCRIPT:-scripts/setup-peoplebot-guest.sh}
  ./install.sh help           Show this help

Online (recommended for a fresh Debian netinstall):
  curl -fsSL ${BASE_URL}/setup-peoplebot-guest.sh | sudo bash

Examples:
  sudo ./install.sh --iface ${GUEST_IFACE:-enp0s3} --ip ${GUEST_IP:-192.168.1.108}
  sudo ./install.sh --files-only       # restore recovery/ files on any host

This is a post-install script only. It does not install Debian or create boot
media. All options are passed through to setup-peoplebot-guest.sh.
EOF
}

case "${1:-}" in
    guest)          shift; exec "${GUEST_SCRIPT}" "$@" ;;
    help|-h|--help) usage ;;
    *)              exec "${GUEST_SCRIPT}" "$@" ;;
esac
