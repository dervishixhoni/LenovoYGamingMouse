#!/usr/bin/env bash
# Install the GTK app for the current user (no root):
#   ~/.local/bin/lymouse-gtk, its desktop entry and icon.
# Usage: scripts/install-gtk.sh [path/to/lymouse-gtk]   (default: ./lymouse-gtk)
#        scripts/install-gtk.sh --uninstall
set -euo pipefail

cd "$(dirname "$0")/.."

id=io.github.dervishixhoni.LenovoYMouse
data="${XDG_DATA_HOME:-$HOME/.local/share}"
bin="$HOME/.local/bin"

if [ "${1:-}" = --uninstall ]; then
	rm -f "${bin}/lymouse-gtk" "${data}/applications/${id}.desktop" "${data}/icons/hicolor/scalable/apps/${id}.svg"
	echo "uninstalled"
	exit 0
fi

src="${1:-./lymouse-gtk}"
if [ ! -x "${src}" ]; then
	echo "no executable at ${src}; run 'make build-gtk' first" >&2
	exit 1
fi

install -Dm755 "${src}" "${bin}/lymouse-gtk"
install -Dm644 "data/${id}.desktop" "${data}/applications/${id}.desktop"
install -Dm644 "data/${id}.svg" "${data}/icons/hicolor/scalable/apps/${id}.svg"
sed -i "s|^Exec=.*|Exec=${bin}/lymouse-gtk|" "${data}/applications/${id}.desktop"

update-desktop-database "${data}/applications" 2>/dev/null || true
gtk-update-icon-cache -q "${data}/icons/hicolor" 2>/dev/null || true

echo "installed ${bin}/lymouse-gtk; find \"Lenovo Y Mouse\" in your app launcher"
