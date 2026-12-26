#!/usr/bin/env bash
# TV mode from source in an Arch container pinned to the release's Arch day.
# Pictures and logs end up in out/ui. ci/ui-ref.txt says which TV mode, tests/ui-steps.txt what to press.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p out/ui cache/pacman cache/ui
ref=$(grep -v '^#' ci/ui-ref.txt | head -1)
rm -rf out/mode
git clone -q --depth 1 -b "$ref" https://github.com/COCONAT10MEN/caelestia-tv-mode.git out/mode
git -C out/mode log -1 --format="$ref %h %s" | tee out/ui/ref.txt
sudo modprobe vgem 2>/dev/null || true
echo "graphics: $(ls /dev/dri 2>&1 | tr "\n" " ")"; dri=(); [ -d /dev/dri ] && dri=(--device /dev/dri) && sudo chmod -R a+rwX /dev/dri
ok=0
docker run --rm --privileged --shm-size 1g "${dri[@]}" -v "$PWD:/w" -v "$PWD/cache/pacman:/var/cache/pacman/pkg" \
    -w /w archlinux:base-devel bash -euo pipefail ci/ui-inside.sh || ok=$?
sudo chown -R "$USER" out cache
exit $ok
