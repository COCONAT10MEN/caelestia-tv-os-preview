#!/usr/bin/env bash
# Builds out/caelestia-tv-<version>-x86_64.iso from profile/ and out/repo (in the container).
set -euo pipefail
. pkgs/caelestia-tv-release/release.env
pacman -S --noconfirm --noprogressbar --needed archiso >/dev/null
rm -rf /tmp/profile /tmp/work; cp -r profile /tmp/profile
sed -i "s#@REPO@#/w/out/repo#;s#@DATE@#${SNAPSHOT//-//}#" /tmp/profile/pacman.conf
[ -z "${CTV_FAST:-}" ] || sed -i "s/'19'/'3'/" /tmp/profile/profiledef.sh
export CTV_VERSION=$VERSION
mkarchiso -v -w /tmp/work -o out /tmp/profile 2>&1 | grep -v "^ *\[.*%\]" | tail -n 400 >out/mkarchiso.log || { tail -120 out/mkarchiso.log; exit 1; }
r=/tmp/work/x86_64/airootfs
grep -iE "error|warning|fail" out/mkarchiso.log | sort -u | head -40 || true
{ echo "== installed size"; du -sxm "$r" | cut -f1
  echo "== biggest packages (MiB)"; pacman -r "$r" -Qi | awk -F': ' '/^Name/{n=$2} /^Installed Size/{split($2,a," ");m=a[1];if(a[2]=="KiB")m/=1024;if(a[2]=="B")m=0;if(a[2]=="GiB")m*=1024;printf "%.0f %s\n",m,n}' | sort -rn | head -40
  echo "== packages"; pacman -r "$r" -Q | wc -l; } | tee out/size.txt
pacman -r "$r" -Q >out/packages.txt
ls -la out/*.iso
