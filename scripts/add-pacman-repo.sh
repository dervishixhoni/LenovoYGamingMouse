#!/usr/bin/env bash
# Add the signed [lymouse] pacman repository to this machine (Arch, Manjaro):
# trusts the package signing key and adds the repo to /etc/pacman.conf.
# Then install with: sudo pacman -Sy lymouse lymouse-gtk
#
# Usage: scripts/add-pacman-repo.sh            add the repo (asks for sudo)
#        scripts/add-pacman-repo.sh --remove   remove the repo and the key
set -euo pipefail

repo=lymouse
server=https://github.com/dervishixhoni/LenovoYGamingMouse/releases/download/repo
key_url=https://raw.githubusercontent.com/dervishixhoni/LenovoYGamingMouse/main/packaging/arch/lymouse.gpg
conf=/etc/pacman.conf

if [ "$(id -u)" -ne 0 ]; then
	exec sudo "$0" "$@"
fi

tmp=$(mktemp -d)
trap 'rm -rf "${tmp}"' EXIT

get_key() {
	local local_key
	local_key="$(dirname "$(readlink -f "$0")")/../packaging/arch/lymouse.gpg"
	if [ -f "${local_key}" ]; then
		cp "${local_key}" "${tmp}/key.gpg"
	else
		curl -fsSL "${key_url}" -o "${tmp}/key.gpg"
	fi
	local fprs
	fprs=$(gpg --show-keys --with-colons "${tmp}/key.gpg" 2>/dev/null | awk -F: '/^pub/{p=1} p&&/^fpr/{print $10; p=0}')
	if [ "$(wc -l <<<"${fprs}")" -ne 1 ] || [ -z "${fprs}" ]; then
		echo "expected exactly one key in lymouse.gpg" >&2
		exit 1
	fi
	echo "${fprs}"
}

has_section() { grep -q "^\[${repo}\]" "${conf}"; }

remove_section() {
	awk -v hdr="[${repo}]" '
		$0 == hdr { skip = 1; next }
		skip && /^\[/ { skip = 0 }
		!skip' "${conf}" >"${tmp}/pacman.conf"
	cat "${tmp}/pacman.conf" >"${conf}"
}

if [ "${1:-}" = --remove ]; then
	if has_section; then
		cp "${conf}" "${conf}.lymouse.bak"
		remove_section
		echo "removed [${repo}] from ${conf} (backup: ${conf}.lymouse.bak)"
	fi
	fpr=$(get_key)
	pacman-key --delete "${fpr}" >/dev/null 2>&1 && echo "removed key ${fpr}" || true
	exit 0
fi

fpr=$(get_key)
echo "signing key: ${fpr}"
pacman-key --add "${tmp}/key.gpg"
pacman-key --lsign-key "${fpr}"

if has_section; then
	echo "[${repo}] is already in ${conf}"
else
	cp "${conf}" "${conf}.lymouse.bak"
	cat >>"${conf}" <<EOF

[${repo}]
SigLevel = Required DatabaseRequired
Server = ${server}
EOF
	echo "added [${repo}] to ${conf} (backup: ${conf}.lymouse.bak)"
fi

echo "install with: sudo pacman -Sy lymouse lymouse-gtk"
