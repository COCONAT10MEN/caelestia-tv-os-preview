# Caelestia TV OS

A bare-bones Arch Linux system where **[Caelestia TV](https://github.com/COCONAT10MEN/caelestia-tv-mode)
is the whole desktop**: turn the computer on and you're in it, with a controller, a remote or a
keyboard. Made first for an old laptop (Intel Core i3 3rd gen, HD 4000, 4 GB memory, 500 GB disk).

## Put it on a USB stick

Write the ISO with any image writer (for example Ventoy, Rufus in *DD* mode, or
`sudo dd if=caelestia-tv-4.0.0-x86_64.iso of=/dev/sdX bs=4M oflag=sync`), then start the computer
from the stick. **Try it** runs from the stick and changes nothing. **Install** erases the disk you pick.

## Updates

Caelestia TV asks before it updates, always. An update brings Caelestia TV and the system
together, from one exact day of Arch that was started in a test machine on GitHub first. Before
installing, it takes a snapshot; if the new version doesn't start properly three times, the
previous one is put back by itself. Your profiles, history and files aren't part of that.

## Getting to plain Linux

Settings → System → Advanced → **Open a terminal**, or Ctrl+Alt+F2 for a text login. Set an
admin password there first to use `sudo`.

## Build it yourself

Needs Docker, and about 12 GB of free disk:

```bash
ci/container.sh ci/build-packages.sh
ci/container.sh ci/build-iso.sh       # out/caelestia-tv-<version>-x86_64.iso
python3 tests/boot-test.py live out/*.iso screens
```

A new version is a new `VERSION`, `SNAPSHOT` (the Arch day) and `NOTES` in
`pkgs/caelestia-tv-release/release.env`. Everything is built and boot-tested, and only then published.

How it all fits together: [DESIGN.md](DESIGN.md).

## Credits

- [Caelestia KDE](https://github.com/caelestia-kde/caelestia) by ladybug-me, 0xSolanaceae and contributors (GPL-3.0): the logo and motion
- [Arch Linux](https://archlinux.org) and archiso, [KWin](https://invent.kde.org/plasma/kwin), [Quickshell](https://quickshell.org), [mpv](https://mpv.io) and MpvQt
- Rubik (OFL) and Material Symbols (Apache 2.0)
