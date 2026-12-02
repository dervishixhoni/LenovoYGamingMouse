#!/usr/bin/env bash
# Formatting, vet and tests.
#   scripts/check.sh        core packages and the CLI (no GTK needed)
#   scripts/check.sh gtk    the GTK app (needs cgo and GTK 4 / libadwaita headers)
set -euo pipefail

cd "$(dirname "$0")/.."

unformatted="$(gofmt -l .)"
if [ -n "${unformatted}" ]; then
	echo "files need gofmt:" >&2
	echo "${unformatted}" >&2
	exit 1
fi

if [ "${1:-}" = gtk ]; then
	go vet ./cmd/lymouse-gtk
else
	pkgs=(./internal/... ./cmd/lymouse)
	go vet "${pkgs[@]}"
	go test "${pkgs[@]}"
fi
