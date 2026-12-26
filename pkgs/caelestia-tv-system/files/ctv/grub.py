"""The rollback counter GRUB shares with us (a grubenv on the FAT partition) and grub.cfg."""
import os
import re

from .common import Fail, SHARE_DIR, read

EFI = "/efi"
ENV = f"{EFI}/grub/grubenv"
HEADER = "# GRUB Environment Block\n"
SIZE = 1024
MAX_TRIES = 3  # the third start after an update goes back (see grub.cfg)

# Things given to the live system that the installed one needs just as much.
CARRY_ARGS = re.compile(
    r"console=tty[A-Za-z]*\d*(,\d+[a-z0-9]*)?|nomodeset|systemd\.journald\.forward_to_console(=1)?"
    r"|(i915|video|acpi|acpi_backlight|acpi_osi|pci|noapic|nolapic|iommu|intel_iommu|intel_idle)([.=][\w.,:=!-]*)?")
BASE_ARGS = "quiet splash loglevel=3 rd.udev.log_level=3 vt.global_cursor_default=0 panic=10"


def parse_env(text):
    if not text.startswith(HEADER):
        return {}
    return dict(line.split("=", 1) for line in text[len(HEADER):].splitlines()
                if "=" in line and not line.startswith("#"))


def format_env(values):
    body = HEADER + "".join(f"{k}={v}\n" for k, v in sorted(values.items()))
    if len(body.encode()) > SIZE:
        raise Fail("The start settings are too long")
    return body + "#" * (SIZE - len(body.encode()))


def read_env(path=ENV):
    return parse_env(read(path))


def write_env(changes, path=ENV):
    """Change values (None removes one). The file keeps its exact place on the disk, because
    GRUB writes to it by position; both are one small write. Read back to be sure."""
    values = {k: str(v) for k, v in {**read_env(path), **changes}.items() if v is not None}
    data = format_env(values).encode()
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        os.pwrite(fd, data, 0)
        os.ftruncate(fd, SIZE)
        os.fsync(fd)
    finally:
        os.close(fd)
    if read_env(path) != values:
        raise Fail("The start settings couldn't be saved")


def pending(env):
    return env.get("ctv_pending") == "1"


def next_start(env, main=True, old=True):
    """What grub.cfg does next, as (which, tries saved): the same rules, kept here to test
    them against GRUB itself and to explain them."""
    tries, which = env.get("ctv_tries", ""), "main"
    if pending(env):
        tries = {"0": "1", "1": "2"}.get(tries, str(MAX_TRIES))
        if tries == str(MAX_TRIES):
            which = "rollback"
    if not main:
        which = "rollback"
    if not old:
        which = "main"
    return which, tries


def config(uuid, live_cmdline=""):
    if not re.fullmatch(r"[0-9a-fA-F-]{36}", uuid):
        raise Fail("The disk couldn't be prepared")
    extra = [w for w in live_cmdline.split() if CARRY_ARGS.fullmatch(w)]
    text = read(f"{SHARE_DIR}/install/grub.cfg")
    if "@UUID@" not in text:
        raise Fail("The installer's files are missing")
    return text.replace("@UUID@", uuid).replace("@ARGS@", " ".join([BASE_ARGS, *extra]))
