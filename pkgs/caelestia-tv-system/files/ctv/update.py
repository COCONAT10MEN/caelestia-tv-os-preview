"""Updates: look (without touching anything), and make an updated copy to restart into.

The running system is never changed. `apply` snapshots it to @next, updates that copy
completely in a chroot, checks it, and only then swaps the names: the running system becomes
@rollback and the copy becomes @. So nothing is ever half updated: until the swap a failure or
a power cut just leaves a copy to throw away, TV mode isn't pulled apart while it runs, and
after it GRUB goes back by itself unless the new system proves good (health.py, grub.cfg).

Arch is pinned to the day in the newest caelestia-tv-release package, so that package is
looked at first and its package sources are used for the rest.
"""
import json
import os
import re
import shutil
import subprocess
import threading
import urllib.request

from . import grub, health, parse, sysroot
from .common import (BOOT_OK, Fail, RELEASE, STAGED, STATE_FILE, cmdline, finish, is_live, log, progress, read,
                     read_json, run)
from .rootcmds import save_state, write_file

WORK = "/var/cache/caelestia-tv"
NEXT = f"{sysroot.RUN_DIR}/next"
CACHE = health.CACHE
PIN = "caelestia-tv-release"
MIRRORS = "etc/pacman.d/caelestia-tv-mirrorlist"
REPO = "etc/pacman.d/caelestia-tv-repo.conf"
# For tests: package sources to use instead of the release package's own (root's files).
MIRRORS_OVERRIDE = "/etc/caelestia-tv/mirrorlist-override"
REPO_OVERRIDE = "/etc/caelestia-tv/repo-override"
OFFLINE = "The update server can't be reached. Check the internet connection"
GIB = 1024 ** 3


def build_conf(base, mirrors, repo):
    """A pacman.conf like the system's, with its two includes of ours replaced by the given
    text, so it can point at the packages of a newer release."""
    out, had_repo = [], False
    for line in base.splitlines():
        m = re.match(r"\s*Include\s*=\s*(\S+)", line)
        if m and os.path.basename(m[1]) == os.path.basename(MIRRORS):
            out.append(mirrors.strip())
        elif m and os.path.basename(m[1]) == os.path.basename(REPO):
            out.append(repo.strip())
            had_repo = True
        else:
            out.append(line)
    if not had_repo:
        out += ["", repo.strip()]
    return "\n".join(out) + "\n"


def options_only(conf):
    """The [options] part of a pacman.conf."""
    out, section = [], ""
    for line in conf.splitlines():
        m = re.match(r"\s*\[([^\]]+)\]", line)
        section = m[1] if m else section
        if section == "options" and not re.match(r"\s*Include\s*=", line):
            out.append(line)
    return "\n".join(out) + "\n"


def repo_url(repo):
    m = re.search(r"^\s*Server\s*=\s*(\S+)", repo, re.M)
    url = m[1].replace("$repo", "caelestia-tv").replace("$arch", "x86_64").rstrip("/") if m else ""
    return url if re.match(r"(https?|file)://", url) else ""


def fetch_notes(url, latest):
    """What's new, from release.json beside the packages; only if it is about `latest`."""
    if not url:
        return ""
    try:
        with urllib.request.urlopen(f"{url}/release.json", timeout=15) as r:
            data = json.loads(r.read(65536))
        if data.get("version") == latest:
            return clean(data.get("notes"))
    except (OSError, ValueError, AttributeError):
        pass
    return ""


def clean(text):
    return "".join(c for c in str(text or "") if c == "\n" or c.isprintable()).strip()[:4000]


def pacman(conf, db, *args, timeout=1800, **kw):
    return run(["pacman", "--config", conf, "--dbpath", db, "--noconfirm", "--noprogressbar", "--color", "never",
                *args], timeout=timeout, **kw)


def temp_db(name, conf_text):
    """A package database of our own beside the real one: same installed packages, own lists."""
    db = f"{WORK}/{name}"
    os.makedirs(f"{db}/sync", exist_ok=True)
    conf = f"{db}/pacman.conf"
    # Lists of other package sources can be newer than the ones wanted now: start afresh.
    if read(conf) != conf_text:
        shutil.rmtree(f"{db}/sync")
        os.makedirs(f"{db}/sync")
        write_file(conf, conf_text)
    if not os.path.islink(f"{db}/local"):
        os.symlink("/var/lib/pacman/local", f"{db}/local")
    for f in ("db.lck",):  # ours alone (we hold the update lock): left by a power cut
        if os.path.exists(f"{db}/{f}"):
            os.unlink(f"{db}/{f}")
    return conf, db


def installed_version(name):
    r = run(["pacman", "-Q", name])
    return r.stdout.split()[1] if r.returncode == 0 and len(r.stdout.split()) == 2 else ""


def look():
    """What an update would bring: {conf, db, pkgs, current, latest, notes, ...}."""
    base = read("/etc/pacman.conf")
    override = read(REPO_OVERRIDE)
    repo = override or read("/" + REPO)
    mirrors = read(MIRRORS_OVERRIDE) or read("/" + MIRRORS)
    release = read_json(RELEASE)
    if not base or not repo or not mirrors:
        raise Fail("The update settings are missing")
    sysroot.ensure_keyring()

    # 1. Our own small package list: is there a newer release?
    conf, db = temp_db("ours", options_only(base) + "\n" + repo)
    r = pacman(conf, db, "-Syy", timeout=180)  # a few KB: never a question of file dates
    if r.returncode != 0:
        log("pacman -Sy:", r.stderr[-1000:])
        raise Fail(OFFLINE)
    row = parse.packages(pacman(conf, db, "-Sddp", "--print-format", "%r %n %v %s", PIN).stdout)
    have = installed_version(PIN)
    new = next((p["version"] for p in row if p["name"] == PIN), "")
    if new and have and run(["vercmp", new, have]).stdout.strip() == "1":
        # 2. Its package says which Arch day it was tested with.
        cache = f"{WORK}/pin"
        os.makedirs(cache, exist_ok=True)
        r = pacman(conf, db, "--cachedir", cache, "-Sddw", PIN, timeout=180)
        name = pacman(conf, db, "-Sddp", "--print-format", "%l", PIN).stdout.strip().splitlines()
        path = f"{cache}/{os.path.basename(name[-1])}" if name else ""
        if r.returncode != 0 or not os.path.isfile(path):
            log("release package:", r.stderr[-1000:])
            raise Fail(OFFLINE)
        inside = {n: run(["bsdtar", "-xOf", path, n]).stdout for n in (MIRRORS, REPO, RELEASE.lstrip("/"))}
        for f in os.listdir(cache):
            if f != os.path.basename(path):
                os.unlink(f"{cache}/{f}")
        if not inside[MIRRORS].strip() or not inside[REPO].strip():
            raise Fail("The update isn't complete. Try again later")
        mirrors = read(MIRRORS_OVERRIDE) or inside[MIRRORS]
        repo = override or inside[REPO]
        try:
            coming = json.loads(inside[RELEASE.lstrip("/")])
        except ValueError:
            coming = {"version": new.rsplit("-", 1)[0]}
    else:
        coming = release

    # 3. Everything that day has that is newer than what's installed.
    conf_text = build_conf(base, mirrors, repo)
    conf, db = temp_db("all", conf_text)
    for f in os.listdir(f"{db}/sync"):
        if f.startswith("caelestia-tv."):  # always fresh too; Arch's big lists of a day never change
            os.unlink(f"{db}/sync/{f}")
    r = pacman(conf, db, "-Sy", timeout=600)
    if r.returncode != 0:
        log("pacman -Sy:", r.stderr[-1000:])
        raise Fail(OFFLINE)
    r = pacman(conf, db, "-Sup", "--print-format", "%r %n %v %s", timeout=120)
    if r.returncode != 0:
        log("pacman -Sup:", (r.stdout + r.stderr)[-2000:])
        raise Fail("This update doesn't fit this system. Try again later")
    pkgs = parse.packages(r.stdout)
    latest = str(coming.get("version", ""))
    return {"conf": conf, "conf_text": conf_text, "db": db, "pkgs": pkgs, "current": str(release.get("version", "")),
            "latest": latest, "notes": fetch_notes(repo_url(repo), latest) or clean(coming.get("notes")),
            "bytes": sum(p["size"] for p in pkgs)}


def check():
    if is_live():
        v = read_json(RELEASE).get("version", "")
        return finish(available=False, current=v, latest=v, notes="", downloadMB=0, system=False)
    if os.path.exists(STAGED):  # Already installed: it only needs the restart.
        v = read_json(RELEASE).get("version", "")
        return finish(available=False, current=v, latest=v, notes="", downloadMB=0, system=False, needsRestart=True)
    with sysroot.lock("update", "An update is already running"):
        p = look()
    return finish(available=bool(p["pkgs"]), current=p["current"], latest=p["latest"],
                  notes=p["notes"] if p["pkgs"] else "", downloadMB=round(p["bytes"] / 1e6),
                  system=any(x["repo"] != "caelestia-tv" for x in p["pkgs"]),
                  # This exact version was tried here and went back: worth saying before asking.
                  failedBefore=bool(p["pkgs"]) and read_json(STATE_FILE).get("failed") == p["latest"])


def on_low_battery():
    base = "/sys/class/power_supply"
    low, plugged = False, False
    for d in os.listdir(base) if os.path.isdir(base) else []:
        kind, scope = read(f"{base}/{d}/type").strip(), read(f"{base}/{d}/scope").strip()
        if kind in ("Mains", "USB") and read(f"{base}/{d}/online").strip() == "1":
            plugged = True
        if kind == "Battery" and scope != "Device" and read(f"{base}/{d}/status").strip() == "Discharging":
            cap = read(f"{base}/{d}/capacity").strip()
            low = low or (cap.isdigit() and int(cap) < 30)
    return low and not plugged


def folder_size(path):
    total = 0
    for d, _, files in os.walk(path):
        for f in files:
            try:
                total += os.lstat(f"{d}/{f}").st_size
            except OSError:
                pass
    return total


def download(argv, total, start, end):
    """Run a pacman -w, telling how far it is by what has arrived."""
    before = folder_size(CACHE)
    stop = threading.Event()

    def watch():
        while not stop.wait(1):
            got = max(0, folder_size(CACHE) - before)
            progress(start + (end - start) * min(1, got / max(1, total)), "Downloading the update")

    t = threading.Thread(target=watch, daemon=True)
    t.start()
    try:
        r = run(argv, timeout=6 * 3600)
        if r.returncode != 0 and "signature" not in r.stderr:
            had = folder_size(CACHE)
            r = run(argv, timeout=6 * 3600)  # a dropped connection: goes on where it was
            if r.returncode != 0 and folder_size(CACHE) <= had:
                # Stuck: a damaged half file must not get in the way the next time.
                for f in os.listdir(CACHE):
                    if f.endswith(".part"):
                        os.unlink(f"{CACHE}/{f}")
    finally:
        stop.set()
        t.join()
    if r.returncode != 0:
        log("download:", r.stderr[-3000:])
        raise Fail("The update didn't pass its safety check" if re.search(r"signature|corrupt|PGP", r.stderr)
                   else "The download stopped. Check the internet connection and try again")


def upgrade(count, start, end):
    """The full upgrade inside the copy. Only this decides whether the copy is used."""
    argv = ["chroot", NEXT, "pacman", "--config", "/run/ctv-pacman.conf", "--noconfirm", "--noprogressbar",
            "--color", "never", "-Su"]
    env = {"PATH": "/usr/bin:/usr/sbin", "LC_ALL": "C.UTF-8", "HOME": "/root", "SYSTEMD_OFFLINE": "1"}
    p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         errors="replace", env=env)
    done, tail, errors = 0, [], []
    for line in p.stdout:
        tail = (tail + [line.rstrip()])[-60:]
        if line.startswith("error:"):
            errors.append(line.rstrip())
        if re.match(r"(\(\s*\d+/\d+\) )?(upgrading|installing|reinstalling) ", line):
            done += 1
            progress(start + (end - start) * min(1, done / max(1, count)), "Installing the update")
    if p.wait() != 0:
        log("pacman -Su:", "\n".join(tail))
        raise Fail("The update couldn't be installed")
    # A failed install script or hook doesn't fail pacman. verify() checks what matters for
    # starting, and the next start decides (it goes back by itself); keep the reason.
    if errors:
        log("pacman -Su:", "\n".join(errors))


def verify():
    sysroot.check_kernel(NEXT)
    for f in ("usr/bin/kwin_wayland", "usr/bin/quickshell", "usr/bin/greetd", "usr/lib/caelestia-tv/session",
              "usr/lib/caelestia-tv/system-root", "usr/share/caelestia-tv/mode/bin/tv-mode", "usr/lib/systemd/systemd"):
        if not os.path.exists(f"{NEXT}/{f}"):
            log("missing after the update:", f)
            raise Fail("The update isn't complete")
    r = sysroot.chroot(NEXT, "pacman", "-Dk", timeout=300)
    if r.returncode != 0:
        log("pacman -Dk:", r.stdout[-2000:])
        raise Fail("The update isn't complete")


def swap(top):
    """The copy becomes the system for the next start. GRUB copes with a power cut after any
    of these lines (no @ -> it starts @rollback)."""
    sysroot.subvolume_delete(f"{top}/@rollback")
    sysroot.sync(top)
    grub.write_env({"ctv_pending": 1, "ctv_tries": 0})
    try:
        os.rename(f"{top}/@", f"{top}/@rollback")
        try:
            os.rename(f"{top}/@next", f"{top}/@")
        except OSError:
            os.rename(f"{top}/@rollback", f"{top}/@")
            raise
    except OSError:
        grub.write_env({"ctv_pending": None, "ctv_tries": None})
        raise


def apply():
    if is_live():
        raise Fail("Install Caelestia TV on this device first")
    with sysroot.lock("update", "An update is already running"), sysroot.awake("Installing an update"):
        if os.path.exists(STAGED):
            return finish(needsRestart=True)
        device, sub = sysroot.root_volume()
        if sub != "@" or not os.path.isfile(grub.ENV):
            raise Fail("Restart first, then try again" if sub else "This system can't update itself")
        if grub.pending(grub.read_env()) or ("ctv.try" in cmdline() and not os.path.exists(BOOT_OK)):
            raise Fail("The last update is still being checked. Try again in a few minutes")
        if on_low_battery():
            raise Fail("The battery is low. Plug in the charger first")
        progress(0.01, "Looking for the update")
        plan = look()
        if not plan["pkgs"]:
            return finish(needsRestart=False)
        free = os.statvfs("/").f_bavail * os.statvfs("/").f_frsize
        need = plan["bytes"] * 5 + GIB  # the packages, and them unpacked beside the old files
        if free < need:
            raise Fail(f"There isn't enough space: {(need - free) / GIB:.1f} GB more is needed")
        # Whatever plays on the TV comes first.
        os.nice(10)
        run(["ionice", "-c", "2", "-n", "7", "-p", str(os.getpid())])
        sysroot.private_mounts()
        sysroot.mount_top(device)
        top = sysroot.TOP
        progress(0.05, "Making a copy of the system")
        swapped = False
        try:
            sysroot.subvolume_delete(f"{top}/@next")
            sysroot.sync(top)
            run(["btrfs", "subvolume", "snapshot", f"{top}/@", f"{top}/@next"], check=True, timeout=300,
                error="The system couldn't be copied")
            sysroot.mount(device, NEXT, "subvol=@next", sysroot.MOUNT_OPTS, fstype="btrfs")
            os.makedirs(CACHE, exist_ok=True)
            sysroot.bind_system(NEXT, CACHE, "/var/log")
            write_inner_conf(plan)
            prepare(plan)
            upgrade(len(plan["pkgs"]), 0.55, 0.8)
            progress(0.82, "Preparing the next start")
            sysroot.install_kernel(NEXT)
            progress(0.95, "Checking the update")
            verify()
            for root in (NEXT, ""):
                save_state(root, **{"from": plan["current"], "to": plan["latest"], "rolledBack": None, "failed": None})
            sysroot.unmount(NEXT)
            sysroot.copy_settings("/", f"{top}/@next")
            sysroot.sync(top)
            swap(top)
            swapped = True
            write_file(STAGED, "")
            os.sync()
        except BaseException:
            if not swapped:
                cleanup(top)
            raise
        return finish(needsRestart=True)


def prepare(plan):
    """All downloads, checked against the package keys, before anything is installed."""
    gpg = f"{NEXT}/etc/pacman.d/gnupg"
    common = ["pacman", "--config", plan["conf"], "--dbpath", plan["db"], "--gpgdir", gpg, "--cachedir", CACHE,
              "--noconfirm", "--noprogressbar", "--color", "never"]
    # New keys come first: newer packages can be signed with them.
    if any(p["name"] == "archlinux-keyring" for p in plan["pkgs"]):
        r = run([*common, "-Sddw", "archlinux-keyring"], timeout=600)
        if r.returncode != 0:
            log("keyring:", r.stderr[-1000:])
            raise Fail("The download stopped. Check the internet connection and try again")
    sync = f"{NEXT}/var/lib/pacman/sync"
    shutil.rmtree(sync, ignore_errors=True)
    os.makedirs(sync)
    for f in os.listdir(f"{plan['db']}/sync"):
        if os.path.isfile(f"{plan['db']}/sync/{f}"):
            shutil.copy2(f"{plan['db']}/sync/{f}", f"{sync}/{f}")
            os.chmod(f"{sync}/{f}", 0o644)
            os.chown(f"{sync}/{f}", 0, 0)
    if any(p["name"] == "archlinux-keyring" for p in plan["pkgs"]):
        r = sysroot.chroot(NEXT, "pacman", "--config", "/run/ctv-pacman.conf", "--noconfirm", "-Sdd", "archlinux-keyring")
        if r.returncode != 0:
            log("keyring:", (r.stdout + r.stderr)[-1000:])
            raise Fail("The package keys couldn't be updated")
    run(["gpgconf", "--homedir", gpg, "--kill", "all"], timeout=30)
    download([*common, "-Suw"], plan["bytes"], 0.06, 0.55)
    run(["gpgconf", "--homedir", gpg, "--kill", "all"], timeout=30)


def inner_conf(conf):
    """The pacman.conf used inside the copy.

    - The start image is made once at the end, where a failure is seen (a hook's isn't).
    - Signatures were checked by prepare(), which put exactly these files in the cache (only
      root can write there); pacman still compares them with the package lists. Asking again
      here would make it look online for the signatures of unsigned packages."""
    conf = re.sub(r"^\s*(SigLevel|LocalFileSigLevel|RemoteFileSigLevel)\s*=.*$", r"\1 = Never", conf, flags=re.M)
    return re.sub(r"^\s*\[options\].*$", "[options]\nHookDir = /run/ctv-hooks/\nHookDir = /etc/pacman.d/hooks/",
                  conf, count=1, flags=re.M)


def write_inner_conf(plan):
    hooks = f"{NEXT}/run/ctv-hooks"
    os.makedirs(hooks)
    names = {"60-mkinitcpio-remove.hook", "90-mkinitcpio-install.hook"}
    base = f"{NEXT}/usr/share/libalpm/hooks"
    names |= {n for n in os.listdir(base) if "mkinitcpio" in n}
    for n in names:
        os.symlink("/dev/null", f"{hooks}/{n}")
    write_file(f"{NEXT}/run/ctv-pacman.conf", inner_conf(plan["conf_text"]))


def cleanup(top):
    """Throw the copy away. The running system was never touched."""
    try:
        if any(m[0] == NEXT for m in sysroot.mounts()):
            sysroot.unmount(NEXT)
        if os.path.isdir(f"{top}/@next"):
            sysroot.subvolume_delete(f"{top}/@next")
        sysroot.sync(top)
    except Exception as e:  # noqa: BLE001 - the first problem is the one to tell; retried next time
        log("cleanup:", repr(e))


def ack():
    save_state(rolledBack=None)
    return finish()
