"""The installer: copies the live system from the USB stick to a disk. Works offline."""
import json
import os
import re
import shutil
import subprocess
import time

from . import grub, parse, sysroot
from .common import Fail, cmdline, finish, is_live, log, progress, read, read_json, run
from .rootcmds import write_file

SOURCE = "/run/archiso/airootfs"
TARGET = f"{sysroot.RUN_DIR}/target"
MIN_GB = 16
LISTED = f"{sysroot.RUN_DIR}/disks.json"  # what was offered, to be sure it's still that disk
UNKNOWN = "The disks can't be read right now. Try again"
SUBVOLUMES = {"@": "/", "@home": "/home", "@var_log": "/var/log",
              # Not in the snapshots: downloaded packages would only fill the rollback copy.
              "@pkg": "/var/cache/pacman/pkg"}
LAYOUT = """label: gpt
size=1MiB, type=21686148-6449-6E6F-744E-656564454649, name="CTV-BIOS"
size=512MiB, type=C12A7328-F81F-11D2-BA4B-00A0C93EC93B, name="CTV-EFI"
type=0FC63DAF-8483-4772-8E79-3D69D8477DE4, name="CTV-SYSTEM"
"""


# ---- disks ------------------------------------------------------------------------------

def parents(device):
    """The whole disks behind a device (through partitions, device mapper and so on)."""
    r = run(["lsblk", "-s", "-n", "-l", "-o", "PATH,TYPE", device], timeout=15, check=True, error=UNKNOWN)
    return {f[0] for f in (line.split() for line in r.stdout.splitlines()) if len(f) == 2 and f[1] == "disk"}


def boot_disks():
    """The disks this live system runs from: mounted, found by the label or id on the kernel
    command line, or copied to memory. Not being able to tell is an error, never an empty
    answer: the USB stick must not end up in the list."""
    found, known = set(), False
    for target, _, _, source in sysroot.mounts():
        if source.startswith("/dev/") and (target.startswith("/run/archiso") or target == "/"):
            known = known or target == "/run/archiso/bootmnt"
            found |= parents(source)
            m = re.match(r"/dev/(loop\d+)$", source)
            back = read(f"/sys/block/{m[1]}/loop/backing_file").strip() if m else ""
            if back:
                src = run(["findmnt", "-n", "-o", "SOURCE", "-T", back], timeout=10).stdout.strip()
                if src.startswith("/dev/"):
                    found |= parents(src)
    args = cmdline()
    r = run(["lsblk", "-J", "-l", "-o", "PATH,UUID,LABEL"], timeout=15, check=True, error=UNKNOWN).stdout
    for d in json.loads(r)["blockdevices"]:
        if (d.get("uuid") and d["uuid"] == args.get("archisosearchuuid")) or \
                (d.get("label") and d["label"] == args.get("archisolabel")) or \
                (d.get("path") and d["path"] == args.get("archisodevice")):
            known = True
            found |= parents(d["path"])
    # Copied to memory, the stick may really be gone.
    if not known and not os.path.isdir("/run/archiso/copytoram"):
        raise Fail(UNKNOWN)
    return found


def lsblk_disks():
    return run(["lsblk", "-J", "-b", "-d", "-o", "PATH,TYPE,SIZE,MODEL,RM,RO,TRAN,SERIAL,WWN"], timeout=20,
               check=True, error=UNKNOWN).stdout


def disks(text=None):
    return parse.disks(text or lsblk_disks(), boot_disks())


def identities(text):
    """What makes each disk that very disk. "seq" is the kernel's own count: another one
    whenever something is plugged in, even at the same name."""
    return {d["path"]: [d.get("model"), d.get("size"), d.get("serial"), d.get("wwn"),
                        read(f"/sys/block/{os.path.basename(d['path'])}/diskseq").strip()]
            for d in json.loads(text)["blockdevices"] if d.get("path")}


def same_disk(disk, now, listed):
    """The disk at this name is the one that was offered to the person (or nothing was)."""
    return disk in now and (not listed or listed.get(disk) == now[disk])


def list_disks():
    text = lsblk_disks()
    out = disks(text)
    write_file(LISTED, json.dumps(identities(text)))
    return finish(disks=out)


def release(disk):
    """Let go of everything an old system on this disk may have running: swap, mounts, LVM,
    RAID, encryption."""
    r = run(["lsblk", "-n", "-l", "-o", "PATH,TYPE", disk], timeout=15)
    inside = [f for f in (line.split() for line in r.stdout.splitlines()) if len(f) == 2]
    paths = {os.path.realpath(p) for p, _ in inside} | {p for p, _ in inside}
    for line in read("/proc/swaps").splitlines()[1:]:
        dev = line.split()[0]
        if dev in paths or os.path.realpath(dev) in paths:
            run(["swapoff", dev], timeout=120)
    for target, _, _, source in reversed(sysroot.mounts()):
        if source in paths or os.path.realpath(source) in paths:
            run(["umount", "-l", target], timeout=60)
    for p, kind in reversed(inside):
        if kind in ("lvm", "crypt", "mpath"):
            run(["dmsetup", "remove", "--retry", p], timeout=30)
        elif kind.startswith(("raid", "md", "linear")):
            run(["mdadm", "--stop", p], timeout=30)


def partition_path(disk, n):
    return f"{disk}p{n}" if disk[-1].isdigit() else f"{disk}{n}"


def settle(*paths):
    run(["udevadm", "settle", "--timeout=15"], timeout=20)
    for _ in range(50):
        if all(os.path.exists(p) for p in paths):
            return
        time.sleep(0.2)
    raise Fail("The disk couldn't be prepared")


def partition(disk):
    bad = "The disk couldn't be prepared. It may be damaged or write-protected"
    r = run(["lsblk", "-n", "-l", "-o", "PATH,TYPE", disk], timeout=15).stdout
    for f in (line.split() for line in r.splitlines()):
        if len(f) == 2 and f[1] == "part":
            run(["wipefs", "-a", "-f", f[0]], timeout=60)
    run(["wipefs", "-a", "-f", disk], timeout=60, check=True, error=bad)
    run(["sfdisk", "--wipe", "always", "--wipe-partitions", "always", disk], input=LAYOUT, timeout=60, check=True,
        error=bad)
    run(["partx", "-u", disk], timeout=30)  # normally sfdisk already told the kernel
    esp, system = partition_path(disk, 2), partition_path(disk, 3)
    settle(esp, system)
    if not os.path.isdir("/sys/firmware/efi"):
        # Some old BIOSes only start disks whose (protective) MBR has an "active" entry.
        # Not on UEFI computers, where the standard says to leave it off.
        run(["sfdisk", "--activate", disk, "1"], timeout=30)
        settle(esp, system)
    # What an earlier system left at the start of the new partitions.
    for p in (esp, system):
        run(["wipefs", "-a", "-f", p], timeout=60)
    run(["mkfs.fat", "-F", "32", "-n", "CTV-EFI", esp], timeout=120, check=True, error=bad)
    run(["mkfs.btrfs", "-q", "-f", "-L", "caelestia-tv", system], timeout=300, check=True, error=bad)
    run(["udevadm", "settle", "--timeout=15"], timeout=20)
    return esp, system


def blkid(device, what):
    v = run(["blkid", "-c", "/dev/null", "-p", "-s", what, "-o", "value", device], timeout=30).stdout.strip()
    if not v:
        raise Fail("The disk couldn't be prepared")
    return v


# ---- files ------------------------------------------------------------------------------

def copy_system(start, end):
    """The live system as it is on the stick (not what changed since it started)."""
    argv = ["rsync", "-aHAX", "--numeric-ids", "--info=progress2", "--no-inc-recursive",
            *(f"--exclude=/{d}/*" for d in ("proc", "sys", "dev", "run", "tmp", "var/tmp", "efi", "home")),
            SOURCE + "/", TARGET + "/"]
    p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                         errors="replace", env=dict(os.environ, LC_ALL="C.UTF-8"))
    os.set_blocking(p.stderr.fileno(), False)
    last, buf = -1, ""
    while chunk := p.stdout.read(80):
        buf = (buf + chunk)[-300:]
        m = re.findall(r"(\d{1,3})%", buf)
        if m and int(m[-1]) != last:
            last = int(m[-1])
            progress(start + (end - start) * min(100, last) / 100, "Copying Caelestia TV to the disk")
    code = p.wait()
    if code != 0:
        log("rsync:", code, (p.stderr.read() or "")[-2000:])
        raise Fail("Copying stopped. The USB stick or the disk may be damaged")


def live_only(text):
    """The paths in /etc/caelestia-tv/live-only, checked: absolute, no tricks, never a system
    folder itself."""
    out = []
    for line in text.splitlines():
        p = line.strip()
        if not p or p.startswith("#"):
            continue
        if not p.startswith("/") or os.path.normpath(p) != p or p.count("/") < 2:
            raise Fail("The installer's files are damaged")
        out.append(p)
    return out


def remove_live_files():
    listed = live_only(read(f"{SOURCE}/etc/caelestia-tv/live-only"))
    for p in [*listed, "/etc/caelestia-tv/live", "/etc/caelestia-tv/live-only"]:
        path = TARGET + p
        # A link in the way must not lead the removal out of the new system.
        if os.path.realpath(os.path.dirname(path)) != os.path.dirname(path):
            log("not removing", p)
        elif os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path)
        elif os.path.lexists(path):
            os.unlink(path)


def copy_home():
    """TV mode's settings from trying it out (profiles, history), without its caches."""
    home = f"{TARGET}/home/tv"
    os.makedirs(home, exist_ok=True)
    os.chmod(home, 0o700)
    st = os.stat("/home/tv") if os.path.isdir("/home/tv") else None
    for d in (".config", ".local/state", ".local/share"):
        if os.path.isdir(f"/home/tv/{d}"):
            os.makedirs(f"{home}/{d}", exist_ok=True)
            run(["rsync", "-aHAX", f"/home/tv/{d}/", f"{home}/{d}/"], timeout=900)
    uid, gid = (st.st_uid, st.st_gid) if st else (1000, 1000)
    for d in ("", "/.config", "/.local", "/.local/state", "/.local/share"):
        if os.path.isdir(home + d):
            os.chown(home + d, uid, gid)


def fstab(system_uuid, esp_uuid):
    opts = "rw," + sysroot.MOUNT_OPTS
    # No subvol= for /: it is chosen by GRUB (@ or @rollback), and stays right in both.
    lines = [f"UUID={system_uuid} / btrfs {opts} 0 0"]
    lines += [f"UUID={system_uuid} {where} btrfs {opts},subvol={name} 0 0"
              for name, where in SUBVOLUMES.items() if where != "/"]
    lines.append(f"UUID={esp_uuid} /efi vfat rw,noatime,fmask=0133,dmask=0022,nofail,x-systemd.device-timeout=15s 0 2")
    return "# Caelestia TV OS\n" + "\n".join(lines) + "\n"


def install_grub(disk, system_uuid):
    """Both starts (BIOS and UEFI) on every disk, sharing /efi/grub. Whichever the computer
    has now, the disk also starts in another one."""
    for argv in (["--target=i386-pc", "--boot-directory=/efi", "--recheck", disk],
                 ["--target=x86_64-efi", "--efi-directory=/efi", "--boot-directory=/efi", "--removable", "--no-nvram"]):
        r = sysroot.chroot(TARGET, "grub-install", *argv, timeout=300)
        if r.returncode != 0:
            log("grub-install:", r.stderr[-2000:])
            raise Fail("The start menu couldn't be installed")
    os.makedirs(f"{TARGET}/efi/grub", exist_ok=True)
    write_file(f"{TARGET}/efi/grub/grub.cfg", grub.config(system_uuid, read("/proc/cmdline")))
    grub.write_env({}, f"{TARGET}/efi/grub/grubenv")
    if os.path.isdir("/sys/firmware/efi/efivars"):
        # Also a proper entry in this computer's own start list; not every firmware allows it.
        run(["mount", "-t", "efivarfs", "efivarfs", f"{TARGET}/sys/firmware/efi/efivars"])
        r = sysroot.chroot(TARGET, "grub-install", "--target=x86_64-efi", "--efi-directory=/efi",
                           "--boot-directory=/efi", "--bootloader-id=CaelestiaTV", timeout=300)
        if r.returncode != 0:
            log("grub-install (firmware entry):", r.stderr[-1000:])


def check():
    sysroot.check_kernel(TARGET)
    for f in ("efi/EFI/BOOT/BOOTX64.EFI", "efi/grub/grub.cfg", "efi/grub/grubenv", "efi/grub/i386-pc/normal.mod",
              "efi/grub/x86_64-efi/normal.mod", "etc/fstab", "usr/lib/caelestia-tv/session"):
        if not os.path.isfile(f"{TARGET}/{f}"):
            log("missing after installing:", f)
            raise Fail("The installation isn't complete")
    if os.path.exists(f"{TARGET}/etc/caelestia-tv/live"):
        raise Fail("The installation isn't complete")


# ---- all of it --------------------------------------------------------------------------

def install(disk, confirm):
    if not is_live():
        raise Fail("Caelestia TV is already installed here")
    if disk != confirm:
        raise Fail("The disk wasn't confirmed")
    if not os.path.isfile(f"{SOURCE}/usr/lib/caelestia-tv/system-root"):
        raise Fail("The USB stick can't be read. Start from it again")
    with sysroot.lock("install", "An installation is already running"), sysroot.awake("Installing Caelestia TV"):
        # Exactly what the list offers: a whole, writable disk that isn't the live system's.
        found = next((d for d in disks() if d["path"] == disk), None)
        if not found or os.path.realpath(disk) != disk:
            raise Fail("That disk can't be used")
        if found["sizeGB"] < MIN_GB:
            raise Fail(f"This disk is too small: at least {MIN_GB} GB is needed")
        listed = read_json(LISTED)
        mine = identities(lsblk_disks())
        if not same_disk(disk, mine, listed):
            raise Fail("The disks have changed. Choose the disk again")
        progress(0.01, "Preparing the disk")
        release(disk)  # in everyone's view of the mounts, so before making our own
        sysroot.private_mounts()
        # Looked at once more, right before the first write.
        if not same_disk(disk, identities(lsblk_disks()), mine) or disk in boot_disks():
            raise Fail("The disks have changed. Choose the disk again")
        esp, system = partition(disk)
        try:
            write_system(disk, esp, system)
        finally:
            if any(m[0].startswith(TARGET) for m in sysroot.mounts()):
                sysroot.unmount(TARGET)
    return finish(needsRestart=True)


def write_system(disk, esp, system):
    system_uuid, esp_uuid = blkid(system, "UUID"), blkid(esp, "UUID")
    sysroot.mount_top(system)
    for name in SUBVOLUMES:
        run(["btrfs", "subvolume", "create", f"{sysroot.TOP}/{name}"], timeout=60, check=True,
            error="The disk couldn't be prepared")
    sysroot.unmount(sysroot.TOP)
    for name, where in SUBVOLUMES.items():
        sysroot.mount(system, (TARGET + where).rstrip("/"), f"subvol={name}", sysroot.MOUNT_OPTS, fstype="btrfs")
    progress(0.04, "Copying Caelestia TV to the disk")
    copy_system(0.04, 0.72)

    progress(0.73, "Setting up")
    for d, mode in (("tmp", 0o1777), ("var/tmp", 0o1777), ("efi", 0o755), ("var/log/journal", 0o2755),
                    # Plain folders: systemd would make these subvolumes, which snapshots leave out.
                    ("var/lib/machines", 0o700), ("var/lib/portables", 0o700)):
        os.makedirs(f"{TARGET}/{d}", exist_ok=True)
        os.chmod(f"{TARGET}/{d}", mode)
    remove_live_files()
    # Language, Wi-Fi, name and so on from trying it out or setup.
    sysroot.copy_settings("/", TARGET)
    copy_home()
    write_file(f"{TARGET}/etc/fstab", fstab(system_uuid, esp_uuid))
    # A new identity for this computer (the image says "uninitialized").
    write_file(f"{TARGET}/etc/machine-id", run(["systemd-id128", "new"], check=True).stdout, 0o444)

    sysroot.mount(esp, f"{TARGET}/efi", "noatime", fstype="vfat")
    sysroot.bind_system(TARGET)
    progress(0.76, "Preparing the start of the system")
    sysroot.install_kernel(TARGET)
    progress(0.9, "Installing the start menu")
    install_grub(disk, system_uuid)
    progress(0.94, "Making the keys for safe updates")
    try:
        sysroot.ensure_keyring(TARGET)
    except Fail:
        sysroot.ensure_keyring(TARGET)  # starts from nothing; failing twice ends the installation
    progress(0.97, "Finishing")
    check()
    sysroot.sync(TARGET)
    os.sync()
    sysroot.unmount(TARGET)
