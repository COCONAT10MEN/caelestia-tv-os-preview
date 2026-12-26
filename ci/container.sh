#!/usr/bin/env bash
# Run a script inside an Arch container pinned to the release's Arch day:
#   ci/container.sh ci/build-packages.sh
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p out cache/pacman
exec docker run --rm --privileged -v "$PWD:/w" -v "$PWD/cache/pacman:/var/cache/pacman/pkg" \
    -e CTV_MODE_REF -e CTV_FAST -w /w archlinux:base-devel bash -euo pipefail -c '
. pkgs/caelestia-tv-release/release.env
echo "Server = https://archive.archlinux.org/repos/${SNAPSHOT//-//}/\$repo/os/\$arch" >/etc/pacman.d/mirrorlist
sed -i "s/^#\?ParallelDownloads.*/ParallelDownloads = 8/;s/^DownloadUser/#&/" /etc/pacman.conf
pacman -Syyuu --noconfirm --noprogressbar >/tmp/up.log 2>&1 || { tail -40 /tmp/up.log; exit 1; }
exec bash "$@"' _ "$@"
