#!/usr/bin/env bash
# Build the CLI (static linux/amd64) into a release archive in dist/.
# Usage: scripts/build.sh [version]   (default: git describe, or "dev")
set -euo pipefail

cd "$(dirname "$0")/.."

version="${1:-$(git describe --tags --always --dirty 2>/dev/null || echo dev)}"
name="lymouse-${version}-linux-amd64"
out="dist/${name}"

rm -rf "${out}" "dist/${name}.tar.gz"
mkdir -p "${out}"

CGO_ENABLED=0 GOOS=linux GOARCH=amd64 \
	go build -trimpath -ldflags="-s -w -X main.version=${version}" -o "${out}/lymouse" ./cmd/lymouse

cp README.md LICENSE "${out}/"

tar -C dist -czf "dist/${name}.tar.gz" "${name}"

echo "built dist/${name}.tar.gz"
