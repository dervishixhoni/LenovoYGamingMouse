#!/usr/bin/env bash
# Build the Arch packages from packaging/arch and turn them into a signed
# pacman repository named "lymouse" in <outdir>: the packages, lymouse.db,
# lymouse.files and a detached .sig for each.
#
# Usage: scripts/build-arch-repo.sh <outdir> [--unsigned]
# Signing key: ARCH_SIGNING_KEY (armored secret key) and ARCH_SIGNING_PASSPHRASE.
# It must match packaging/arch/lymouse.gpg, which clients trust.
set -euo pipefail

cd "$(dirname "$0")/.."
root=$(pwd)
out=$(realpath -m "${1:?usage: $0 <outdir> [--unsigned]}")
unsigned=${2:-}
repo=lymouse

rm -rf "${out}"
mkdir -p "${out}"

# --- build -------------------------------------------------------------------
build_env=(PKGDEST="${out}" GOCACHE="${GOCACHE:-}" GOMODCACHE="${GOMODCACHE:-}")
if [ "$(id -u)" -eq 0 ]; then
	id builder >/dev/null 2>&1 || useradd -m builder
	chown -R builder: "${root}" "${out}"
	for d in "${GOCACHE:-}" "${GOMODCACHE:-}"; do
		[ -n "${d}" ] && mkdir -p "${d}" && chown -R builder: "${d}"
	done
	(cd packaging/arch && runuser -u builder -- env "${build_env[@]}" makepkg --noconfirm --force)
	chown -R "$(id -u):$(id -g)" "${out}"
else
	(cd packaging/arch && env "${build_env[@]}" makepkg --noconfirm --force)
fi

cd "${out}"
shopt -s nullglob
pkgs=(*.pkg.tar.zst)
[ ${#pkgs[@]} -gt 0 ] || { echo "makepkg produced no packages" >&2; exit 1; }

# --- signing key -------------------------------------------------------------
sign() { :; }
if [ "${unsigned}" = --unsigned ]; then
	echo "warning: building an unsigned repository" >&2
else
	if [ -z "${ARCH_SIGNING_KEY:-}" ]; then
		echo "ARCH_SIGNING_KEY is not set (use --unsigned for a local test)" >&2
		exit 1
	fi
	GNUPGHOME=$(mktemp -d)
	export GNUPGHOME
	trap 'rm -rf "${GNUPGHOME}"' EXIT
	gpg --batch --quiet --pinentry-mode loopback --passphrase-fd 0 \
		--import <(printf '%s\n' "${ARCH_SIGNING_KEY}") <<<"${ARCH_SIGNING_PASSPHRASE:-}"

	want=$(gpg --show-keys --with-colons "${root}/packaging/arch/lymouse.gpg" | awk -F: '/^fpr/{print $10; exit}')
	have=$(gpg --list-secret-keys --with-colons | awk -F: '/^fpr/{print $10; exit}')
	if [ "${want}" != "${have}" ]; then
		echo "signing key ${have:-<none>} is not the key in packaging/arch/lymouse.gpg (${want})" >&2
		exit 1
	fi

	sign() {
		gpg --batch --yes --quiet --pinentry-mode loopback --passphrase-fd 0 \
			--local-user "${want}" --detach-sign --output "$1.sig" "$1" <<<"${ARCH_SIGNING_PASSPHRASE:-}"
	}
fi

# --- repository --------------------------------------------------------------
for p in "${pkgs[@]}"; do
	sign "${p}"
done

repo-add --quiet "${repo}.db.tar.gz" "${pkgs[@]}"

# pacman downloads <repo>.db and <repo>.files; replace symlinks with regular files
# because GitHub release assets cannot be symlinks.
for db in "${repo}.db" "${repo}.files"; do
	rm -f "${db}"
	mv "${db}.tar.gz" "${db}"
	rm -f "${db}.tar.gz.old"*
	sign "${db}"
done

ls -l "${out}"
