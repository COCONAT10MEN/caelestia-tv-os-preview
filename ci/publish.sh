#!/usr/bin/env bash
# Publishes exactly the files the test machines just used (GitHub Actions, main branch only).
# Packages first and the index last, so a TV checking meanwhile sees the old set or the new
# one, never half of each.
set -euo pipefail
. pkgs/caelestia-tv-release/release.env
tag="v$VERSION"
if gh release view "$tag" >/dev/null 2>&1; then
    echo "$tag is already published; bump VERSION in release.env to publish an update."
    exit 0
fi
cd out
sha256sum ./*.iso | sed 's# \./# #' >SHA256SUMS
gh release view repo >/dev/null 2>&1 ||
    gh release create repo --target "$GITHUB_SHA" --prerelease --title "Packages" --notes "What Caelestia TV OS updates from. Not a download for people: get the ISO from the latest release."
gh release upload repo repo/*.pkg.tar.zst --clobber
gh release upload repo repo/caelestia-tv.db repo/caelestia-tv.files --clobber
gh release upload repo repo/release.json --clobber
gh release create "$tag" --target "$GITHUB_SHA" --title "Caelestia TV OS $VERSION" --notes "$NOTES" ./*.iso SHA256SUMS
