#!/usr/bin/env bash
# Builds our packages into out/repo (in the container, as root; makepkg as "build").
set -euo pipefail
. pkgs/caelestia-tv-release/release.env
useradd -m build; echo 'build ALL=(ALL) NOPASSWD: ALL' >/etc/sudoers.d/build
pacman -S --noconfirm --noprogressbar --needed git python cmake ninja extra-cmake-modules python-fonttools qt6-declarative mpvqt namcap >/dev/null
rm -rf out/repo out/update*; mkdir -p out/repo out/update out/update-arch /tmp/b
one() {
    local dest=$1 name=$2; shift 2
    rm -rf "/tmp/b/$name"; cp -r "pkgs/$name" /tmp/b/; chown -R build /tmp/b
    # Dependencies are checked by the ISO build, where everything really is installed.
    (cd "/tmp/b/$name" && sudo -u build env PKGDEST=/tmp/b/out PACKAGER="COCONAT10MEN <83082483+COCONAT10MEN@users.noreply.github.com>" \
        CTV_MODE_REF="${CTV_MODE_REF:-os}" CTV_VERSION="$VERSION" "$@" makepkg -d --noconfirm -f)
    mkdir -p "$dest"; mv /tmp/b/out/*.pkg.tar.zst "$dest/"
}
for p in caelestia-tv-{shell-parts,mode,plugins,system,release}; do
    one out/repo "$p" env
done
repo-add -q out/repo/caelestia-tv.db.tar.gz out/repo/*.pkg.tar.zst
# The same set with the next version number: what the update test installs.
cp out/repo/*.pkg.tar.zst out/update/; rm -f out/update/caelestia-tv-{release,system}-*
sed "s/^VERSION=.*/VERSION=$VERSION.1/;s/^NOTES=.*/NOTES=\"A test update.\"/" pkgs/caelestia-tv-release/release.env >/tmp/b/next.env
one out/update caelestia-tv-release env CTV_RELEASE_ENV=/tmp/b/next.env
one out/update caelestia-tv-system env CTV_VERSION="$VERSION.1"
repo-add -q out/update/caelestia-tv.db.tar.gz out/update/*.pkg.tar.zst
# And one that moves to another day of Arch too, so real system packages change (TEST_SNAPSHOT).
cp out/update/*.pkg.tar.zst out/update-arch/; rm -f out/update-arch/caelestia-tv-release-*
sed -i "s/^SNAPSHOT=.*/SNAPSHOT=$TEST_SNAPSHOT/" /tmp/b/next.env
one out/update-arch caelestia-tv-release env CTV_RELEASE_ENV=/tmp/b/next.env
repo-add -q out/update-arch/caelestia-tv.db.tar.gz out/update-arch/*.pkg.tar.zst
for d in repo update update-arch; do
    bsdtar -xOf out/$d/caelestia-tv-release-*.pkg.tar.zst usr/lib/caelestia-tv/release.json >out/$d/release.json
    # Release assets can't be links.
    for l in caelestia-tv.db caelestia-tv.files; do rm -f "out/$d/$l"; cp "out/$d/$l.tar.gz" "out/$d/$l"; done
done
ls -la out/repo out/update
