# Caelestia TV OS — design contract

A bare-bones Arch-based ISO where **Caelestia TV mode is the whole desktop** (like Steam's
Gaming Mode). First target: an old laptop — Intel Core i3 3rd gen (Ivy Bridge, HD 4000,
Mesa `crocus`), 4 GB DDR3, 500 GB disk. Must also boot on most x86_64 PCs (BIOS and UEFI).

Rules from the owner (COCONAT10MEN), binding on everyone working here:

- **Never** add Claude as an author or co-author anywhere: no `Co-Authored-By: Claude` trailers,
  no Claude author lines in commits, files or docs. Commits are authored as
  `COCONAT10MEN <83082483+COCONAT10MEN@users.noreply.github.com>`.
- No secrets in the repo (only `.env.example`-style templates if ever needed).
- Use other projects as dependencies with credit, never copy their code in. Caelestia KDE
  (GPL-3.0, ladybug-me, 0xSolanaceae and contributors) is fetched from its own repo at package
  build time, with credit.
- No Steam, no 32-bit libs, no NVIDIA proprietary driver, no Flatpak. As light as possible.
- Updates **always ask first** and must never break the OS (tested snapshots + rollback).
- Do not touch the Linux kernel; use Arch's `linux-lts` as shipped.

## Repositories

| Repo | Branch | What |
|---|---|---|
| `COCONAT10MEN/caelestia-tv-mode` | `os` (from `dev`) | TV mode itself, with an OS mode (`TV_OS=1`) |
| `COCONAT10MEN/caelestia-tv-os` | `main` | archiso profile, packages, system helper, CI |

## Layout of caelestia-tv-os

```
DESIGN.md
profile/                 archiso profile (releng-like, trimmed)
  profiledef.sh
  packages.x86_64
  pacman.conf            uses the pinned Arch snapshot + [caelestia-tv] local repo at build time
  airootfs/              live-ISO-only files (autologin into the TV session, live marker)
  grub/ syslinux/ efiboot/
pkgs/
  caelestia-tv-mode/     PKGBUILD: TV mode from caelestia-tv-mode#branch=os, builds the TvMpv player module
  caelestia-tv-plugins/  PKGBUILD: SweetFox + WCO from their public repos
  caelestia-tv-shell-parts/ PKGBUILD: the Caelestia KDE files TV mode reuses (logo, anims), from caelestia-kde
  caelestia-tv-system/   PKGBUILD + files: session, helper, polkit, units, updater, rollback, installer, plymouth theme
  caelestia-tv-release/  PKGBUILD: OS version + pinned Arch snapshot mirrorlist + [caelestia-tv] repo config
tests/
  boot-test.py           QEMU boot + screenshots + key presses + journal checks
.github/workflows/build.yml
```

## Runtime

- One Linux user, `tv` (uid 1000, groups `wheel,video,audio,input,network`), autologged in by
  **greetd** (`initial_session` + `default_session` both = the TV session, so it always comes back).
- Session: `/usr/lib/caelestia-tv/session` starts `kwin_wayland --no-lockscreen --exit-with-session
  /usr/lib/caelestia-tv/session-inner`. `session-inner` exports `TV_OS=1`,
  `TV_PLUGIN_DIR=/usr/share/caelestia-tv/mode`, `CAELESTIA_SHELL_DIR=/usr/share/caelestia-tv/shell-parts`,
  runs `caelestia-tv-system boot-ok --wait` in the background, and runs
  `/usr/share/caelestia-tv/mode/bin/tv-mode open` in a restart loop (back-off; after 5 crashes in
  2 minutes it opens `foot` with a message instead).
- Installed paths: TV mode at `/usr/share/caelestia-tv/mode` (the plugin folder layout unchanged),
  prebuilt TvMpv QML module at `/usr/lib/caelestia-tv/qml` (`bin/tv-player qml` prints it when
  `TV_OS=1` / when that dir exists), system plugins at `/usr/share/caelestia-tv/plugins/<id>/`
  (read-only, updated by system updates; TV mode lists them like installed plugins, marks them
  "Built in" and doesn't offer Remove/Update for them).
- User data stays where TV mode keeps it today (`~/.config`, `~/.local/state`, `~/.cache`) on the
  `@home` subvolume, so a rollback never touches profiles, history or the library.
- Boot splash: Plymouth theme `caelestia-tv` (Caelestia logo, theme colours), quiet boot.
- Linux access: Settings → System → Advanced → **Open a terminal** (`foot`), and Ctrl+Alt+F2 gives
  a text login. `sudo` needs the admin password set in Advanced (off until set).

## The system helper: `caelestia-tv-system`

Python 3, stdlib only, `/usr/bin/caelestia-tv-system`. Runs as `tv`. Anything privileged goes
through `pkexec /usr/lib/caelestia-tv/system-root <subcommand…>` (polkit rule: users in `wheel`
on the active local session may run that one binary without a password). TV mode calls it with
`Quickshell.Io.Process` and reads **one JSON object per line** on stdout. Every command ends with
a final line `{"done": true, "ok": bool, "error": "<plain message>"|null, ...result}`. Long
commands stream `{"progress": 0..1, "stage": "<plain words>"}` lines first. Exit code 0 on ok.
Unknown command → `{"done":true,"ok":false,"error":"unknown command"}`.

| Command | Result (fields on the final line) |
|---|---|
| `info` | `os, version, snapshot (YYYY-MM-DD), live (bool), installed (bool), hostname, setupDone, cpu, gpu, ram` |
| `setup done` / `setup reset` | marks `/var/lib/caelestia-tv/setup-done` |
| `wifi state` | `enabled, connected, ssid, signal` |
| `wifi list` | `networks: [{ssid, signal 0-100, secure, connected, saved}]` (rescans) |
| `wifi connect SSID` (password on stdin, may be empty) | `ssid` |
| `wifi forget SSID` / `wifi enable on|off` | — |
| `ethernet state` | `connected, device` |
| `bt state` / `bt enable on|off` | `enabled, available` |
| `bt scan [SECONDS]` | streams `{"device": {...}}`, final `devices: [{mac, name, kind: controller|remote|audio|keyboard|mouse|other, paired, connected}]` |
| `bt pair MAC` / `bt connect MAC` / `bt remove MAC` | — |
| `display list` | `outputs: [{name, connected, current: {w,h,hz}, modes: [{w,h,hz}], scale}]` (kscreen-doctor -j) |
| `display set OUTPUT WxH@HZ` | — |
| `sound outputs` | `outputs: [{id, name, kind: hdmi|speakers|headphones|bluetooth|other, default}]` (wpctl) |
| `sound set ID` | — |
| `time zones` | `zones: [..], current, ntp` |
| `time set-zone ZONE` / `time ntp on|off` | — |
| `locale set LANG` / `keyboard set LAYOUT` | — (en_US and ar_EG ship generated) |
| `hostname set NAME` | — |
| `power off|reboot|suspend` | — |
| `update check` | `available, current, latest, notes (plain text), downloadMB, system (bool: Arch packages change too)` |
| `update apply` | streams progress; final `needsRestart` |
| `update status` | `pending (bool), rolledBack (bool), from, to` (`rolledBack` stays true until `update ack`) |
| `update ack` | clears the rolled-back notice |
| `boot-ok [--wait]` | marks this boot healthy (see Rollback); `--wait` waits until `tv-mode running` is true for 20 s |
| `install disks` | `disks: [{path, model, sizeGB, removable, isBootMedium}]` (never lists the live USB) |
| `install run DISK --confirm DISK` | streams progress; wipes DISK; final `needsRestart` |
| `admin-password set` / `admin-password clear` | enables/disables `sudo` for `tv`. stdin of `set`: one line (the new password) the first time, two lines (current, then new) when there is one already; of `clear`: the current password. `info` has `adminPassword` (bool). Setting the first one is open to anything running as `tv` on purpose: there is nothing to ask for yet, and a TV with a remote has no keyboard login |
| `terminal` | opens `foot` on the TV |
| `logs` | last 200 journal lines (for a support screen) |

## Updates (both TV mode and the system)

- Our pacman repo `[caelestia-tv]` lives in the release assets of the `repo` release (rolling tag) of
  `caelestia-tv-os`: `https://github.com/COCONAT10MEN/caelestia-tv-os/releases/download/repo/`
  (the repo has to be public for devices to download it).
- Arch itself is pinned: `caelestia-tv-release` owns `/etc/pacman.d/caelestia-tv-mirrorlist` =
  `Server = https://archive.archlinux.org/repos/YYYY/MM/DD/$repo/os/$arch`. CI builds and
  boot-tests against that exact date; bumping the date is a new `caelestia-tv-release` version.
  So devices only ever get an Arch package set that already booted in CI.
- `update check`: sync our repo + the pinned Arch repos into a temp db (`checkupdates`-style, never
  touching the live db) and report.
- `update apply`: everything is downloaded first; `@` is then copied (a snapshot, `@next`) and the
  whole upgrade happens in that copy, so the running system is never half updated. Once the copy
  checks out it takes `@`'s place, and the version that was running becomes `@rollback`. TV mode then
  asks to restart.
- There are no separate system updates: a release is the ISO, TV mode and one Arch day together
  (`VERSION`, `SNAPSHOT` and `NOTES` in `pkgs/caelestia-tv-release/release.env`). System packages
  change only when a release moves `SNAPSHOT`.
- TV mode checks on start and every 6 hours (only when idle, never during a video), shows a notice
  "A new update is ready" and a badge on Settings → System → Updates, and **asks** before applying.

## Rollback

Disk layout (installer): GPT, 1 MiB `bios_grub`, 512 MiB FAT ESP (`/efi`), rest btrfs with subvolumes
`@` (/, including /boot), `@home` (/home), `@var_log`, `@pkg` (downloaded packages), `@rollback` (the
version before the last update). GRUB is installed for both `i386-pc` and `x86_64-efi --removable`.
Its `grub.cfg` is one fixed file on the FAT partition, beside the grubenv (GRUB can't write to btrfs).

1. After an update: grubenv `ctv_pending=1`, `ctv_tries=0`.
2. GRUB: while `ctv_pending=1`, each start adds one to `ctv_tries`; from the third, or at once when the
   kernel can't be loaded, it starts `@rollback` (its own kernel too) with `ctv.rolledback=1`. A kernel
   panic restarts by itself, and so does a start where TV mode doesn't come up within 5 minutes.
3. `boot-ok` on a normal start clears both. On a `ctv.rolledback=1` start it puts `@rollback` back as
   `@` (the bad one is kept as `@broken-<date>`), notes `rolledBack` for TV mode to tell, and restarts once.

`/home` is its own subvolume: neither an update nor a rollback touches it.

## The installer

The live ISO boots straight into TV mode. Setup's first page offers **Try it** or **Install**.
Install: pick a disk (with size and model, the USB itself never listed), a plain warning that
everything on it is erased, confirm by pressing a button twice. `install run` copies the live root
(the squashfs, not the overlay) to `@`, removes live-only files (archiso hooks, live autologin
marker), writes fstab, crypttab-free, `mkinitcpio -P` with the normal `linux-lts` preset,
installs GRUB (BIOS + UEFI), enables services, creates `tv`, copies the user's live-session TV mode
settings if any, then asks to restart. Offline: no network needed.

## TV mode in OS mode (`TV_OS=1`) — branch `os` of caelestia-tv-mode

- Runs with no Caelestia desktop: reuses the Caelestia parts from `CAELESTIA_SHELL_DIR` as today
  (the `caelestia-tv-shell-parts` package installs them there), a built-in default colour scheme
  when `~/.local/state/caelestia/scheme.json` is missing, PINs stored without KWallet (a file in
  `~/.local/state/caelestia-tv-mode/`, hashed), no KDE-desktop-only calls (claimScreen,
  DesktopNotifs, kscreen claim, the plugin updater for itself).
- **Games:** when Steam and ATLauncher are both absent, the Games tab stays but shows a clean
  empty state: "Games aren't available on this device".
- **Exit → Power:** Restart, Power off, Sleep; no "back to the desktop".
- **First-run setup** (OS mode, until `setupDone`): Welcome (Try it / Install on the live ISO) →
  Language → Wi-Fi (skipped when wired) → Time zone (guessed, confirm) → TV name → Create the
  first profile (name, picture, optional PIN) — the local account system — → the existing short
  tour → Done (`setup done`). Clean, controller-first, same look as the rest of TV mode.
- **Settings → System:** Wi-Fi, Bluetooth (controllers, remotes, headphones), Screen
  (resolution), Sound output, Time and language, Updates (check, what's new, update now, rolled
  back notice), Power and sleep, About (version, snapshot date, hardware), Advanced (admin
  password, open a terminal, logs, reset setup).
- Startup: the existing boot animation, then the profile picker. Everything controller-first.

## Tests (CI)

`tests/boot-test.py` boots the ISO in QEMU (KVM on GitHub's runners; `-m 4096`, `-smp 2`,
`-vga virtio`), with `console=ttyS0 systemd.journald.forward_to_console=1` added, waits for the
`CTV-READY` line (the session prints it to `/dev/kmsg` once `tv-mode running` is true), takes
screenshots through QMP `screendump` at each stage (boot splash, setup pages, home, each tab,
settings → system), drives it with key presses, and fails on any QML `TypeError`/`ReferenceError`/
`is not a type`/`module ... not installed` line in the journal. Screenshots go to the `ci-screens`
branch under `<run-number>/`.
