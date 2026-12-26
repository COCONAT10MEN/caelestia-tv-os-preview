"""Is this start good? The counter GRUB keeps, the watchdog, and going back for good."""
import os
import time

from . import grub, sysroot
from .common import BOOT_OK, Fail, RELEASE, STAGED, cmdline, finish, is_live, log, read, read_json, run
from .rootcmds import save_state, write_file

UNHEALTHY = ("/usr/lib/caelestia-tv/test-unhealthy", "/etc/caelestia-tv/test-unhealthy")
WATCHDOG_FILE = "/etc/caelestia-tv/watchdog-seconds"
CACHE = "/var/cache/pacman/pkg"


def version(root):
    return read_json(root + RELEASE).get("version", "")


def swap_back(top, stamp):
    """@rollback becomes @ for good; the failed system is kept once as @broken-<date>.
    Returns the failed version ("" when unknown). Safe to be cut off at any point: GRUB
    starts @rollback while there is no @ (see grub.cfg)."""
    failed = ""
    if os.path.isdir(f"{top}/@"):
        failed = version(f"{top}/@")
        broken = f"{top}/@broken-{stamp}"
        os.rename(f"{top}/@", broken)
        try:
            os.rename(f"{top}/@rollback", f"{top}/@")
        except OSError:
            os.rename(broken, f"{top}/@")
            raise
    else:
        os.rename(f"{top}/@rollback", f"{top}/@")
    return failed


def prune(top, keep=1):
    """Only the newest broken copy stays; leftovers of an unfinished update go."""
    broken = sorted(d for d in os.listdir(top) if d.startswith("@broken-"))
    for d in broken[:-keep] + (["@next"] if os.path.isdir(f"{top}/@next") else []):
        try:
            sysroot.subvolume_delete(f"{top}/{d}")
        except Fail as e:
            log(d, e)


def clear_cache():
    try:
        names = os.listdir(CACHE)
    except OSError:
        return
    for n in names:
        if ".pkg.tar" in n:
            try:
                os.unlink(f"{CACHE}/{n}")
            except OSError:
                pass


def rollback_finish():
    """On a start GRUB sent to @rollback: make it the system again, then restart once."""
    device, sub = sysroot.root_volume()
    if "ctv.rolledback" not in cmdline() or sub != "@rollback":
        return finish(changed=False)
    sysroot.private_mounts()
    sysroot.mount_top(device)
    failed = swap_back(sysroot.TOP, time.strftime("%Y%m%d-%H%M%S"))
    log(f"went back from {failed or 'an unfinished update'} to {version('')}")
    save_state(rolledBack=True, **{"from": version(""), "to": failed, "failed": failed or None})
    # @ and @rollback are settled on the disk before GRUB is told to start @ again.
    sysroot.sync(sysroot.TOP)
    grub.write_env({"ctv_pending": None, "ctv_tries": None})
    prune(sysroot.TOP)
    sysroot.sync(sysroot.TOP)
    run(["systemctl", "--no-block", "reboot"], timeout=20)
    return finish(changed=True)


def boot_ok():
    if any(os.path.exists(p) for p in UNHEALTHY):
        raise Fail("This start is marked as unhealthy for a test")
    if is_live() or sysroot.root_volume()[0] is None:
        write_file(BOOT_OK, "")
        return finish()
    if "ctv.rolledback" in cmdline() and sysroot.root_volume()[1] == "@rollback":
        return rollback_finish()  # normally done by caelestia-tv-rollback.service already
    if os.path.exists(STAGED):
        # This is the old system, with an update waiting for a restart: the new one has to
        # prove itself, so its counter stays.
        return finish()
    if grub.pending(grub.read_env()):
        grub.write_env({"ctv_pending": None, "ctv_tries": None})
        log(f"update to {version('')} is good")
        clear_cache()
    write_file(BOOT_OK, "")
    return finish()


def watchdog_seconds():
    try:
        return max(60, min(3600, int(read(WATCHDOG_FILE).strip())))
    except ValueError:
        return 480


def boot_watchdog():
    """While an update is on trial: no healthy start in time means restart (one more try, or
    back to the old version: GRUB decides)."""
    if "ctv.try" not in cmdline():
        return finish()
    limit = watchdog_seconds()
    while time.monotonic() < limit:  # counted from the start of the kernel
        if os.path.exists(BOOT_OK):
            return finish()
        time.sleep(2)
    log(f"TV mode didn't come up in {limit} seconds after an update: restarting")
    os.sync()
    run(["systemctl", "--no-block", "reboot"], timeout=20)
    time.sleep(90)
    run(["systemctl", "reboot", "--force", "--force"], timeout=20)
    return finish(False, "The restart didn't work")


def carry():
    """At shutdown with an update waiting: settings changed since it was prepared go along."""
    device, sub = sysroot.root_volume()
    if not os.path.exists(STAGED) or sub != "@rollback":
        return finish()
    sysroot.private_mounts()
    sysroot.mount_top(device)
    sysroot.copy_settings("/", f"{sysroot.TOP}/@")
    sysroot.sync(sysroot.TOP)
    return finish()
