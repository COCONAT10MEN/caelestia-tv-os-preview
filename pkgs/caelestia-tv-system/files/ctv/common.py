"""Shared by the `tv`-side command and the privileged helper: output, running programs,
argument checks and where things live. Standard library only."""
import json
import os
import re
import subprocess
import sys

STATE_DIR = "/var/lib/caelestia-tv"
RUN_DIR = "/run/caelestia-tv"
SHARE_DIR = "/usr/share/caelestia-tv"
RELEASE = "/usr/lib/caelestia-tv/release.json"
SETUP_DONE = f"{STATE_DIR}/setup-done"
ADMIN_SET = f"{STATE_DIR}/admin-password"  # only tells the screens; the helper looks itself
STATE_FILE = f"{STATE_DIR}/state.json"
BOOT_OK = f"{RUN_DIR}/boot-ok"
STAGED = f"{RUN_DIR}/update-staged"
LIVE_MARKER = "/etc/caelestia-tv/live"


class Fail(Exception):
    """An error with a message made for the person at the TV."""


# ---- one JSON object per line -----------------------------------------------------------

def emit(obj):
    try:
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    except (BrokenPipeError, ValueError):
        # Whoever was reading went away. Long work (an update) still finishes cleanly.
        sys.stdout = open(os.devnull, "w", encoding="utf-8")


def progress(value, stage):
    emit({"progress": round(min(1.0, max(0.0, float(value))), 3), "stage": stage})


def finish(ok=True, error=None, **result):
    emit({"done": True, "ok": bool(ok), "error": None if ok else (error or "Something went wrong"), **result})
    return 0 if ok else 1


def log(*words):
    print("caelestia-tv:", *words, file=sys.stderr, flush=True)


# ---- programs ---------------------------------------------------------------------------

def run(argv, input=None, timeout=60, env=None, check=False, error=None):
    """Run a program (never through a shell). With check, a failure raises Fail(error)."""
    full = dict(os.environ, LC_ALL="C.UTF-8", **(env or {}))
    try:
        r = subprocess.run(argv, input=input, capture_output=True, text=True, errors="replace",
                           timeout=timeout, env=full, **({} if input is not None else {"stdin": subprocess.DEVNULL}))
    except FileNotFoundError:
        r = subprocess.CompletedProcess(argv, 127, "", f"{argv[0]}: not installed")
    except subprocess.TimeoutExpired as e:
        out = e.stdout.decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        r = subprocess.CompletedProcess(argv, 124, out, "timed out")
    if check and r.returncode != 0:
        log(" ".join(map(str, argv)), "->", r.returncode, (r.stderr or r.stdout).strip()[-2000:])
        raise Fail(error or "Something went wrong")
    return r


# ---- argument checks --------------------------------------------------------------------

PATTERNS = {
    "mac": r"[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}",
    "onoff": r"on|off",
    "zone": r"[A-Za-z0-9_+-]+(/[A-Za-z0-9_+-]+){0,2}",
    "lang": r"[a-z]{2,3}_[A-Z]{2}(\.UTF-8)?",
    "layout": r"[a-z]{2,8}(,[a-z]{2,8}){0,3}",
    "output": r"[A-Za-z][A-Za-z0-9-]{0,31}",
    "mode": r"[0-9]{3,5}x[0-9]{3,5}@[0-9]{1,3}(\.[0-9]{1,3})?",
    "disk": r"/dev/(sd[a-z]{1,2}|vd[a-z]{1,2}|xvd[a-z]|nvme[0-9]{1,2}n[0-9]{1,2}|mmcblk[0-9]{1,2})",
    "seconds": r"[0-9]{1,3}",
    "sound": r"[A-Za-z0-9_.:+-]{1,200}(\|[A-Za-z0-9_.:+-]{1,200})?",
    "power": r"off|reboot|suspend",
}
WRONG = {
    "mac": "That isn't a Bluetooth address", "zone": "That time zone isn't known",
    "lang": "That language isn't known", "layout": "That keyboard layout isn't known",
    "disk": "That isn't a disk", "mode": "That isn't a screen mode",
}


def arg(kind, value):
    if not isinstance(value, str) or not re.fullmatch(PATTERNS[kind], value, re.ASCII):
        raise Fail(WRONG.get(kind, "That value isn't valid"))
    return value


def ssid(value):
    raw = value.encode("utf-8", "surrogateescape")
    if not 1 <= len(raw) <= 32 or b"\0" in raw:
        raise Fail("That isn't a Wi-Fi name")
    return value


def device_name(value):
    """What the person calls the TV: any printable text, up to 60 characters."""
    value = " ".join(value.split())
    if not 1 <= len(value) <= 60 or not value.isprintable():
        raise Fail("That name can't be used")
    return value


def hostname_from(name):
    """A network name made from the TV's name ("Living Room" -> "living-room")."""
    h = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40].strip("-")
    return h or "caelestia-tv"


def password_line(text):
    """The first line of stdin, as a password."""
    pw = text.split("\n", 1)[0].rstrip("\r")
    if len(pw) > 256 or any(ord(c) < 32 or ord(c) == 127 for c in pw):
        raise Fail("That password can't be used")
    return pw


# ---- the system -------------------------------------------------------------------------

def read(path, default=""):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return default


def read_json(path, default=None):
    try:
        v = json.loads(read(path))
        return v if isinstance(v, dict) else (default or {})
    except ValueError:
        return default or {}


def is_live():
    return os.path.exists(LIVE_MARKER) or os.path.isdir("/run/archiso")


def cmdline():
    """The kernel command line as a dict (a word without = maps to an empty string)."""
    out = {}
    for w in read("/proc/cmdline").split():
        k, _, v = w.partition("=")
        out[k] = v
    return out
