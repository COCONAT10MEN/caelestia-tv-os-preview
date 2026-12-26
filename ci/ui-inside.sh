#!/usr/bin/env bash
# In the container (root): install what the OS has, lay TV mode out as the OS does, run it.
set -euo pipefail
t() { echo "== $(date +%T) $*"; }
. pkgs/caelestia-tv-release/release.env
echo "Server = https://archive.archlinux.org/repos/${SNAPSHOT//-//}/\$repo/os/\$arch" >/etc/pacman.d/mirrorlist
sed -i "s/^#\?ParallelDownloads.*/ParallelDownloads = 12/;s/^DownloadUser/#&/;s/^CheckSpace/#&/" /etc/pacman.conf
# Only what the ISO itself has (from "# Session" on), so a missing package shows here too.
mapfile -t pk < <(sed -n '/^# Session/,$p' profile/packages.x86_64 | grep -vE '^(#|$|caelestia-|greetd|plymouth|networkmanager|bluez|sof-firmware|wireless-regdb|wpa_supplicant|pacman-contrib)')
t packages
pacman -Syyuu --needed --noconfirm --noprogressbar "${pk[@]}" git cmake ninja extra-cmake-modules >/tmp/up.log 2>&1 || { tail -40 /tmp/up.log; exit 1; }

t modules
useradd -m build; useradd -m -u 1000 tv 2>/dev/null || useradd -m tv
key=$(cat pkgs/caelestia-tv-release/release.env pkgs/caelestia-tv-shell-parts/{PKGBUILD,tokens/*} | sha1sum | cut -c1-12)
if [ ! -f cache/ui/parts-$key.pkg.tar.zst ]; then
    rm -f cache/ui/parts-*; cp -r pkgs/caelestia-tv-shell-parts /tmp/parts; chown -R build /tmp/parts
    (cd /tmp/parts && sudo -u build env PKGDEST=/tmp/parts/out makepkg -d --noconfirm -f) >/tmp/parts.log 2>&1 || { tail -40 /tmp/parts.log; exit 1; }
    cp /tmp/parts/out/*.pkg.tar.zst cache/ui/parts-$key.pkg.tar.zst
fi
bsdtar -xf cache/ui/parts-$key.pkg.tar.zst -C / usr
key=$(cat pkgs/caelestia-tv-release/release.env out/mode/player/* | sha1sum | cut -c1-12)
if [ ! -d cache/ui/player-$key ]; then
    rm -rf cache/ui/player-*
    { cmake -S out/mode/player -B /tmp/player -G Ninja -DCMAKE_BUILD_TYPE=Release && cmake --build /tmp/player; } >/tmp/player.log 2>&1 || { tail -40 /tmp/player.log; exit 1; }
    cp -r /tmp/player/qml cache/ui/player-$key
fi
cp -r cache/ui/player-$key/TvMpv /usr/lib/caelestia-tv/qml/
D=/usr/share/caelestia-tv/mode
cp -r out/mode $D
for p in sweetfox wco; do git clone -q --depth 1 https://github.com/COCONAT10MEN/caelestia-tv-mode-$p.git /usr/share/caelestia-tv/plugins/$p || echo "no plugin $p"; done
# Test only: the window can save itself as a picture.
python3 - $D/app/shell.qml <<'P'
import sys, re
p = sys.argv[1]; s = open(p).read()
s, n = re.subn(r"(\n\s*)TvRoot \{", r"\1TvRoot {\1    id: uiTestRoot", s, count=1)
assert n, "no TvRoot in shell.qml"
i = s.rstrip().rindex("}")
s = s[:i] + '''
    IpcHandler {
        target: "uitest"
        function grab(path: string): string {
            return uiTestRoot.grabToImage(r => console.info("[uitest] saved " + path + " " + r.saveToFile(path))) ? "ok" : "no";
        }
    }
}
'''
open(p, "w").write(s)
P
fc-cache -f
t media
M=/tmp/media; mkdir -p "$M/Videos/Shows/Test Show/Season 1" "$M/Videos/Movies" "$M/Music"
ffmpeg -v error -f lavfi -i testsrc2=s=640x360:r=24 -f lavfi -i sine=440 -t 90 -c:v libx264 -preset ultrafast -c:a aac "$M/a.mkv"
for e in 1 2 3; do cp $M/a.mkv "$M/Videos/Shows/Test Show/Season 1/Test Show S01E0$e.mkv"; done
cp $M/a.mkv "$M/Videos/Movies/Big Test Movie (2019).mkv"
ffmpeg -v error -f lavfi -i sine=330 -t 60 -metadata title="Test Song" -metadata artist="Test Artist" -metadata album="Test Album" "$M/Music/song.mp3"
mkdir -p /tmp/ui && chmod 777 /tmp/ui
t run
python3 tests/ui-drive.py tests/ui-steps.txt /tmp/ui || r=$?
cp -r /tmp/ui/. out/ui/
t done
exit ${r:-0}
