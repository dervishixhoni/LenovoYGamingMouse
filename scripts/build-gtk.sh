#!/usr/bin/env bash
# Build the GTK app (linux/amd64) into a release archive in dist/.
# Needs cgo and the GTK 4 + libadwaita development files; the binary links
# against the system's GTK at runtime.
# Usage: scripts/build-gtk.sh [version]   (default: git describe, or "dev")
set -euo pipefail

cd "$(dirname "$0")/.."

version="${1:-$(git describe --tags --always --dirty --exclude repo 2>/dev/null || echo dev)}"
# keep the version usable in file names (e.g. no "/" from a branch name)
version="${version//[^A-Za-z0-9._+-]/-}"
name="lymouse-gtk-${version}-linux-amd64"
out="dist/${name}"

rm -rf "${out}" "dist/${name}.tar.gz"
mkdir -p "${out}"

CGO_ENABLED=1 GOOS=linux GOARCH=amd64 \
	go build -trimpath -ldflags="-s -w -X main.version=${version}" -o "${out}/lymouse-gtk" ./cmd/lymouse-gtk

cp data/io.github.dervishixhoni.LenovoYMouse.desktop data/io.github.dervishixhoni.LenovoYMouse.svg README.md LICENSE "${out}/"

tar -C dist -czf "dist/${name}.tar.gz" "${name}"

echo "built dist/${name}.tar.gz"
