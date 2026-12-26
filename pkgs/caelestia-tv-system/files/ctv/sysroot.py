"""Working on a system that isn't the running one (the disk being installed, or the copy an
update is made in): mounts, chroot, subvolumes, the kernel. All mounts are made in a private
mount namespace, so they vanish with the helper, however it ends."""
import contextlib
import fcntl
import os
import re
import shutil
import subprocess

from .common import Fail, RUN_DIR, SHARE_DIR, log, read, run

TOP = f"{RUN_DIR}/top"
MOUNT_OPTS = "noatime,compress=zstd:1"
KERNEL = "linux-lts"

# Settings of this device, kept when the system is installed or swapped for an updated copy.
SETTINGS = [
    "etc/NetworkManager/system-connections", "var/lib/bluetooth", "var/lib/NetworkManager/NetworkManager.state",
    "etc/localtime", "etc/hostname", "etc/machine-info", "etc/locale.conf", "etc/vconsole.conf",
    "etc/X11/xorg.conf.d/00-keyboard.conf", "etc/sudoers.d/50-caelestia-tv", "var/lib/caelestia-tv/setup-done",
    "var/lib/caelestia-tv/admin-password",
]


@contextlib.contextmanager
def lock(name, busy):
    os.makedirs(RUN_DIR, exist_ok=True)
    with open(f"{RUN_DIR}/{name}.lock", "w", encoding="ascii") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Fail(busy) from None
        yield


@contextlib.contextmanager
def awake(why):
    """No sleep (closed lid, idle) in the middle of long work."""
    try:
        p = subprocess.Popen(["systemd-inhibit", "--what=sleep:handle-lid-switch", "--who=Caelestia TV", f"--why={why}",
                              "sleep", "infinity"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
    except OSError:
        p = None
    try:
        yield
    finally:
        if p:
            p.terminate()
            p.wait()


def private_mounts():
    os.unshare(os.CLONE_NEWNS)
    run(["mount", "--make-rprivate", "/"], check=True)


def mount(source, target, *opts, fstype=None):
    os.makedirs(target, exist_ok=True)
    argv = ["mount", *(["-t", fstype] if fstype else []), *(["-o", ",".join(opts)] if opts else []), source, target]
    run(argv, check=True, error="The disk couldn't be opened")


def unmount(path):
    if run(["umount", "-R", path]).returncode != 0:
        run(["umount", "-R", "-l", path])


def mounts():
    """[(mount point, path inside its filesystem, type, source)] from the kernel."""
    out = []
    for line in read("/proc/self/mountinfo").splitlines():
        left, _, right = line.partition(" - ")
        a, b = left.split(" "), right.split(" ")
        if len(a) > 4 and len(b) > 1:
            out.append(tuple(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), x) for x in (a[4], a[3], b[0], b[1])))
    return out


def root_volume():
    """(device, subvolume) of the running system when it is one of ours, else (None, None)."""
    m = [x for x in mounts() if x[0] == "/"]
    if m and m[-1][2] == "btrfs" and m[-1][1] in ("/@", "/@rollback"):
        return m[-1][3], m[-1][1][1:]
    return None, None


def mount_top(device):
    mount(device, TOP, "subvolid=5", "noatime", fstype="btrfs")


def bind_system(root, *binds):
    """What programs run inside another root expect: /proc, /sys, /dev, /run, /tmp."""
    for d in ("proc", "sys", "dev", "run", "tmp"):
        os.makedirs(f"{root}/{d}", exist_ok=True)
    mount("proc", f"{root}/proc", "nosuid", "noexec", "nodev", fstype="proc")
    mount("sys", f"{root}/sys", "nosuid", "noexec", "nodev", "ro", fstype="sysfs")
    run(["mount", "--rbind", "/dev", f"{root}/dev"], check=True)
    mount("run", f"{root}/run", "nosuid", "nodev", "mode=0755", fstype="tmpfs")
    mount("tmp", f"{root}/tmp", "nosuid", "nodev", "mode=1777", fstype="tmpfs")
    for b in binds:
        os.makedirs(root + b, exist_ok=True)
        run(["mount", "--bind", b, root + b], check=True)


def chroot(root, *argv, timeout=1800, **kw):
    return run(["chroot", root, *argv], timeout=timeout,
               env={"SYSTEMD_OFFLINE": "1", "TMPDIR": "/var/tmp", "HOME": "/root"}, **kw)


# ---- subvolumes -------------------------------------------------------------------------

def subvolume_delete(path):
    if not os.path.isdir(path):
        return
    # Something may have made subvolumes inside it (systemd does, for containers).
    r = run(["btrfs", "subvolume", "list", "-o", path], timeout=60)
    name = os.path.basename(path)
    inner = [m[1] for m in re.finditer(r" path (.+)$", r.stdout, re.M) if m[1].startswith(name + "/")]
    for p in sorted(inner, key=len, reverse=True):
        run(["btrfs", "subvolume", "delete", os.path.join(os.path.dirname(path), p)], timeout=120)
    run(["btrfs", "subvolume", "delete", "--commit-after", path], timeout=300, check=True,
        error="An old copy of the system couldn't be removed")


def sync(path):
    run(["btrfs", "filesystem", "sync", path], timeout=600, check=True, error="The disk couldn't be written")


def copy_settings(src, dst):
    """Copy this device's settings between two roots; what is gone in src goes in dst too."""
    for p in SETTINGS:
        a, b = os.path.join(src, p), os.path.join(dst, p)
        if os.path.isdir(a) and not os.path.islink(a):
            os.makedirs(b, exist_ok=True)
            run(["rsync", "-aHAX", "--delete", a + "/", b + "/"], timeout=120, check=True)
        elif os.path.lexists(a):
            os.makedirs(os.path.dirname(b), exist_ok=True)
            run(["rsync", "-aHAX", a, b], timeout=60, check=True)
        elif os.path.isfile(b) or os.path.islink(b):
            os.unlink(b)
    # Only the TV account's password: the rest of the file belongs to the system in dst.
    line = next((x for x in read(f"{src}/etc/shadow").splitlines() if x.startswith("tv:")), None)
    old = read(f"{dst}/etc/shadow")
    new = re.sub(r"^tv:.*$", lambda _: line, old, flags=re.M) if line else old
    if new != old:
        path = f"{dst}/etc/shadow"
        st = os.stat(path)
        fd = os.open(path + ".ctv", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(new)
            os.fchown(f.fileno(), st.st_uid, st.st_gid)
            os.fchmod(f.fileno(), st.st_mode & 0o7777)
            f.flush()
            os.fsync(f.fileno())
        os.replace(path + ".ctv", path)


# ---- kernel and keys --------------------------------------------------------------------

def kernel_dir(root):
    """The newest installed linux-lts in root (its folder in /usr/lib/modules)."""
    base = f"{root}/usr/lib/modules"
    found = [f"{base}/{d}" for d in (os.listdir(base) if os.path.isdir(base) else [])
             if read(f"{base}/{d}/pkgbase").strip() == KERNEL and os.path.isfile(f"{base}/{d}/vmlinuz")]
    if not found:
        raise Fail("The system's kernel is missing")
    return max(found, key=lambda d: os.stat(f"{d}/vmlinuz").st_mtime)


def install_kernel(root):
    """Kernel and start image into root's /boot, with this package's settings for them."""
    src = f"{root}{SHARE_DIR}/install"
    os.makedirs(f"{root}/etc/mkinitcpio.conf.d", exist_ok=True)
    os.makedirs(f"{root}/etc/mkinitcpio.d", exist_ok=True)
    os.makedirs(f"{root}/boot", exist_ok=True)
    os.makedirs(f"{root}/var/tmp", exist_ok=True)
    shutil.copyfile(f"{src}/mkinitcpio.conf", f"{root}/etc/mkinitcpio.conf.d/caelestia-tv.conf")
    shutil.copyfile(f"{src}/{KERNEL}.preset", f"{root}/etc/mkinitcpio.d/{KERNEL}.preset")
    if not os.path.isfile(f"{root}/etc/vconsole.conf"):
        if os.path.islink(f"{root}/etc/vconsole.conf"):
            os.unlink(f"{root}/etc/vconsole.conf")
        shutil.copyfile(f"{src}/vconsole.conf", f"{root}/etc/vconsole.conf")
    shutil.copyfile(f"{kernel_dir(root)}/vmlinuz", f"{root}/boot/vmlinuz-{KERNEL}")
    image = f"{root}/boot/initramfs-{KERNEL}.img"
    with contextlib.suppress(FileNotFoundError):
        os.unlink(image)
    r = chroot(root, "mkinitcpio", "-p", KERNEL)
    if r.returncode != 0:
        log("mkinitcpio:", (r.stdout + r.stderr)[-3000:])
        raise Fail("The start image couldn't be made")
    check_kernel(root)


def check_kernel(root):
    kernel, image = f"{root}/boot/vmlinuz-{KERNEL}", f"{root}/boot/initramfs-{KERNEL}.img"
    try:
        with open(kernel, "rb") as a, open(f"{kernel_dir(root)}/vmlinuz", "rb") as b:
            good = a.read() == b.read()
        good = good and os.path.getsize(image) > 8 * 1024 * 1024
    except OSError:
        good = False
    if not good:
        raise Fail("The start files aren't complete")


def ensure_keyring(root=""):
    """Arch's (and our) package signing keys, made on this device the first time. A marker
    says they were made completely, and which: anything else is thrown away and made again."""
    home = f"{root}/etc/pacman.d/gnupg"
    marker = f"{home}/caelestia-tv-ready"
    rings = ["archlinux"]
    if os.path.exists(f"{root}/usr/share/pacman/keyrings/caelestia-tv.gpg"):
        rings.append("caelestia-tv")
    if read(marker).split() == rings:
        return
    pre = ["chroot", root] if root else []
    kill = [*pre, "gpgconf", "--homedir", "/etc/pacman.d/gnupg", "--kill", "all"]
    if os.path.isdir(home):
        run(kill, timeout=30)
        shutil.rmtree(home)
    bad = "The package keys couldn't be made"
    try:
        run([*pre, "pacman-key", "--init"], timeout=300, check=True, error=bad)
        run([*pre, "pacman-key", "--populate", *rings], timeout=600, check=True, error=bad)
    finally:
        run(kill, timeout=30)
    os.sync()
    with open(marker, "w", encoding="ascii") as f:
        f.write(" ".join(rings) + "\n")
        f.flush()
        os.fsync(f.fileno())
