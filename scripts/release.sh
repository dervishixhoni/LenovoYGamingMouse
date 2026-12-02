#!/usr/bin/env bash
# Upload built tarballs and SHA256SUMS to the GitHub release for a tag.
# Usage: scripts/release.sh <tag> <dir with *.tar.gz>   (needs GH_TOKEN, GITHUB_REPOSITORY)
set -euo pipefail

tag="$1"
cd "$2"

sha256sum *.tar.gz > SHA256SUMS

if gh release view "${tag}" --repo "${GITHUB_REPOSITORY}" >/dev/null 2>&1; then
	gh release upload "${tag}" *.tar.gz SHA256SUMS --repo "${GITHUB_REPOSITORY}" --clobber
else
	gh release create "${tag}" *.tar.gz SHA256SUMS --repo "${GITHUB_REPOSITORY}" --generate-notes
fi
