#!/usr/bin/env bash
# out/ui -> the ci-screens branch, in folder $1.
set -euo pipefail
cd "$(dirname "$0")/.."
src=$PWD/out/ui; [ -d "$src" ] || exit 0
auth=$(git config --get-regexp 'http.*extraheader' | head -1 | cut -d' ' -f2-)
url=$(git remote get-url origin)
for n in 1 2 3 4 5 6 7 8; do
    rm -rf /tmp/screens; mkdir /tmp/screens; cd /tmp/screens; git init -q -b ci-screens
    git config user.name COCONAT10MEN; git config user.email 83082483+COCONAT10MEN@users.noreply.github.com
    git config http.https://github.com/.extraheader "$auth"; git remote add origin "$url"
    git fetch -q --depth 1 origin ci-screens && git reset -q --hard FETCH_HEAD || true
    rm -rf "$1"; cp -r "$src" "$1"
    git add "$1"; git commit -qm "$1"
    git push -q origin HEAD:ci-screens && exit 0
    sleep $((RANDOM % 4 + 1))
done
exit 1
