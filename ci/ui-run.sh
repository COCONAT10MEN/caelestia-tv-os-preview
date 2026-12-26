#!/usr/bin/env bash
# TV mode from source in an Arch container pinned to the release's Arch day.
# Pictures and logs end up in out/ui. ci/ui-ref.txt says which TV mode, tests/ui-steps.txt what to press.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p out/ui cache/pacman cache/ui
ref=$(grep -v '^#' ci/ui-ref.txt | head -1)
rm -rf out/mode
# (A branch, a tag or a whole commit id.)
git init -q out/mode
git -C out/mode fetch -q --depth 1 https://github.com/COCONAT10MEN/caelestia-tv-mode.git "$ref"
git -C out/mode checkout -q FETCH_HEAD
git -C out/mode log -1 --format="$ref %h %s" | tee out/ui/ref.txt
ok=0
docker run --rm --security-opt seccomp=unconfined --security-opt apparmor=unconfined --cap-add SYS_ADMIN --cap-add SYS_NICE --cap-add SYS_PTRACE --shm-size 1g -v "$PWD:/w" -v "$PWD/cache/pacman:/var/cache/pacman/pkg" \
    -w /w archlinux:base-devel bash -euo pipefail ci/ui-inside.sh || ok=$?
sudo chown -R "$USER" out cache
exit $ok
