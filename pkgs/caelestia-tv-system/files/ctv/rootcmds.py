"""The privileged commands (see system-root)."""
import ctypes
import fcntl
import hmac
import importlib
import json
import os
import re
import sys
import tempfile
import time
import uuid

from . import parse
from .common import (ADMIN_SET, Fail, RUN_DIR, SETUP_DONE, STATE_FILE, arg, device_name, finish, hostname_from, log,
                     password_line, read, read_json, run, ssid)

NM_DIR = "/etc/NetworkManager/system-connections"
SUDOERS = "/etc/sudoers.d/50-caelestia-tv"


def write_file(path, text, mode=0o644):
    """Replace a file in one step (a power cut leaves the old one or the new one)."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".ctv-", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape") as f:
            f.write(text)
            f.flush()
            os.fchmod(f.fileno(), mode)
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def save_state(root="", **changes):
    path = root + STATE_FILE
    s = read_json(path)
    s.update(changes)
    write_file(path, json.dumps({k: v for k, v in s.items() if v is not None}) + "\n")


def remove(path):
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


def stdin_password():
    return password_line(sys.stdin.read(4096))


# ---- setup, power, logs -----------------------------------------------------------------

def setup_done():
    write_file(SETUP_DONE, "")
    return finish()


def setup_reset():
    remove(SETUP_DONE)
    return finish()


def power(what):
    if what != "suspend":
        os.sync()
    r = run(["systemctl", "--no-block", {"off": "poweroff"}.get(what, what)], timeout=20)
    return finish(r.returncode == 0, "That didn't work")


def logs():
    r = run(["journalctl", "-b", "-n", "200", "--no-pager", "-o", "short", "-q"], timeout=30)
    return finish(lines=r.stdout.splitlines())


def ready():
    """Tells the test machine (and the journal) that TV mode is on screen, once per boot."""
    flag = f"{RUN_DIR}/ready"
    if not os.path.exists(flag):
        os.makedirs(RUN_DIR, exist_ok=True)
        with open("/dev/kmsg", "w", encoding="ascii") as k:
            k.write("<2>CTV-READY\n")  # 2: still shown on the console with "quiet"
        write_file(flag, "")
    return finish()


# ---- Wi-Fi ------------------------------------------------------------------------------

def keyfile_text(value):
    """A string in NetworkManager's key file format."""
    value = value.replace("\\", "\\\\")
    return "\\s" * (len(value) - len(value.lstrip(" "))) + value.lstrip(" ")


def wifi_keyfile(name, password, security, hidden):
    """The connection file for a network. security is nmcli's words ("WPA2 WPA3") or None."""
    raw = name.encode("utf-8", "surrogateescape")
    words = (security or "").split()
    lines = ["[connection]", f"id={keyfile_text(re.sub(r'[^ -~]', '_', name))}", f"uuid={wifi_uuid(name)}",
             "type=wifi", "", "[wifi]", "mode=infrastructure", "ssid=" + "".join(f"{b};" for b in raw)]
    if hidden:
        lines.append("hidden=true")
    if "802.1X" in words:
        raise Fail("This network needs a user name, which isn't supported")
    if password:
        lines += ["", "[wifi-security]"]
        if "WEP" in words:
            lines += ["key-mgmt=none", "wep-key-type=1", f"wep-key0={keyfile_text(password)}"]
        elif "WPA3" in words and not {"WPA1", "WPA2"} & set(words):
            lines += ["key-mgmt=sae", f"psk={keyfile_text(password)}"]
        else:
            if not 8 <= len(password.encode()) <= 63 and not re.fullmatch(r"[0-9a-fA-F]{64}", password):
                raise Fail("Wi-Fi passwords have at least 8 characters")
            lines += ["key-mgmt=wpa-psk", f"psk={keyfile_text(password)}"]
    return "\n".join(lines + ["", "[ipv4]", "method=auto", "", "[ipv6]", "method=auto", ""])


def wifi_uuid(name):
    return str(uuid.uuid5(uuid.UUID("5f0f3c1e-5c0e-4b52-9b52-6d1f7c0a7e11"), name.encode("utf-8", "surrogateescape").hex()))


def saved_uuids(name):
    r = run(["nmcli", "-t", "-f", "TYPE,UUID", "connection", "show"], timeout=10).stdout
    out = []
    for f in map(parse.split_terse, r.splitlines()):
        if len(f) > 1 and f[0] == "802-11-wireless":
            got = run(["nmcli", "-g", "802-11-wireless.ssid", "connection", "show", f[1]], timeout=10).stdout
            if got.strip("\n") and parse.split_terse(got.strip("\n"))[0] == name:
                out.append(f[1])
    return out


def wifi_connect(name):
    password = stdin_password()
    run(["nmcli", "radio", "wifi", "on"], timeout=10)
    scan = ["nmcli", "-t", "-f", "IN-USE,SIGNAL,SECURITY,SSID", "device", "wifi", "list", "--rescan"]
    security = parse.wifi_security(run([*scan, "auto"], timeout=30).stdout, name)
    if security is None:
        security = parse.wifi_security(run([*scan, "yes"], timeout=30).stdout, name)
    old = saved_uuids(name)
    if not password and old:
        r = run(["nmcli", "-w", "45", "connection", "up", "uuid", old[0]], timeout=60)
        if r.returncode != 0:
            log("wifi:", r.stderr)
            raise Fail("Couldn't connect. The password may have changed")
        return finish(ssid=name)
    if security and not password and "OWE" not in security:
        raise Fail("This network needs a password")
    uid = wifi_uuid(name)
    path = f"{NM_DIR}/caelestia-tv-{uid}.nmconnection"
    before = read(path, None)
    write_file(path, wifi_keyfile(name, password, security, security is None), 0o600)
    run(["nmcli", "connection", "load", path], timeout=15)
    r = run(["nmcli", "-w", "45", "connection", "up", "uuid", uid], timeout=60)
    if r.returncode != 0:
        log("wifi:", r.stderr)
        if before is None:
            run(["nmcli", "connection", "delete", "uuid", uid], timeout=15)
            remove(path)
        else:
            write_file(path, before, 0o600)
            run(["nmcli", "connection", "load", path], timeout=15)
        if security is None:
            raise Fail("That network can't be found")
        raise Fail("Wrong password" if re.search(r"secret|802-11-wireless-security|\bpsk\b", r.stderr, re.I)
                   else "Couldn't connect to this network")
    # An older saved copy of the same network would compete with this one.
    for u in old:
        if u != uid:
            run(["nmcli", "connection", "delete", "uuid", u], timeout=15)
    return finish(ssid=name)


def wifi_forget(name):
    found = saved_uuids(name)
    ok = all(run(["nmcli", "connection", "delete", "uuid", u], timeout=15).returncode == 0 for u in found)
    return finish(bool(found) and ok, "That network isn't saved")


def wifi_enable(value):
    if value == "on":
        run(["rfkill", "unblock", "wifi"], timeout=5)
    return finish(run(["nmcli", "radio", "wifi", value], timeout=15).returncode == 0, "Wi-Fi couldn't be switched")


# ---- time, language, name ---------------------------------------------------------------

def time_zone(zone):
    path = f"/usr/share/zoneinfo/{zone}"
    if not os.path.isfile(path):
        raise Fail("That time zone isn't known")
    run(["timedatectl", "set-timezone", zone], timeout=20, check=True, error="The time zone couldn't be set")
    return finish()


def time_ntp(value):
    run(["timedatectl", "set-ntp", "true" if value == "on" else "false"], timeout=20, check=True,
        error="That couldn't be changed")
    return finish()


def locale(lang):
    lang = lang.removesuffix(".UTF-8")
    have = {x.lower().replace("-", "") for x in run(["locale", "-a"], timeout=10).stdout.split()}
    if f"{lang}.utf8".lower() not in have:
        if not os.path.isfile(f"/usr/share/i18n/locales/{lang}"):
            raise Fail("That language isn't known")
        line = f"{lang}.UTF-8 UTF-8"
        gen = read("/etc/locale.gen")
        if line not in gen.splitlines():
            write_file("/etc/locale.gen", gen.rstrip("\n") + f"\n{line}\n")
        run(["locale-gen"], timeout=300, check=True, error="That language couldn't be set up")
    write_file("/etc/locale.conf", f"LANG={lang}.UTF-8\n")
    return finish()


def keyboard(layout):
    for one in layout.split(","):
        if not os.path.isfile(f"/usr/share/X11/xkb/symbols/{one}"):
            raise Fail("That keyboard layout isn't known")
    # Also picks the matching layout for the text login.
    run(["localectl", "set-x11-keymap", layout], timeout=20, check=True, error="The keyboard couldn't be set")
    return finish()


def hostname(name):
    run(["hostnamectl", "set-hostname", "--static", hostname_from(name)], timeout=20, check=True,
        error="The name couldn't be set")
    run(["hostnamectl", "set-hostname", "--pretty", name], timeout=20)
    return finish()


# ---- the admin password -----------------------------------------------------------------

def stdin_lines():
    text = sys.stdin.read(4096)
    return [password_line(x) for x in text.removesuffix("\n").split("\n")] if text else []


def tv_hash():
    """The TV account's password hash, "" while it has none (then sudo can't be used)."""
    for line in read("/etc/shadow").splitlines():
        f = line.split(":")
        if f[0] == "tv" and len(f) > 1:
            return "" if f[1] in ("", "x") or f[1][0] in "!*" else f[1]
    raise Fail("The TV's account can't be read")


def matches(password, hashed):
    """The system's own crypt(3); Python has none any more. Any doubt is a no."""
    for name in ("libcrypt.so.2", "libcrypt.so.1"):
        try:
            crypt = ctypes.CDLL(name).crypt
        except (OSError, AttributeError):
            continue
        crypt.restype, crypt.argtypes = ctypes.c_char_p, [ctypes.c_char_p, ctypes.c_char_p]
        got = crypt(password.encode(), hashed.encode())
        return bool(got) and len(got) > 12 and hmac.compare_digest(got, hashed.encode())
    log("no crypt library")
    return False


def require_current(current):
    """Anything running as `tv` can call this, so once there is an admin password, changing or
    removing it takes that password. Wrong guesses are slow, and one at a time."""
    hashed = tv_hash()
    if not hashed:
        return
    if not current:
        raise Fail("Enter the current admin password")
    os.makedirs(RUN_DIR, exist_ok=True)
    with open(f"{RUN_DIR}/password.lock", "w", encoding="ascii") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        if not matches(current, hashed):
            time.sleep(2)
            raise Fail("That isn't the current admin password")


def password_set():
    """stdin: the new password, or two lines: the current one, then the new one."""
    given = stdin_lines()
    if len(given) not in (1, 2):
        raise Fail("Enter a password")
    require_current(given[0] if len(given) == 2 else "")
    pw = given[-1]
    if len(pw) < 4:
        raise Fail("Use at least 4 characters")
    run(["chpasswd"], input=f"tv:{pw}\n", timeout=20, check=True, error="The password couldn't be set")
    write_file(SUDOERS, "tv ALL=(ALL:ALL) ALL\n", 0o440)
    write_file(ADMIN_SET, "")
    return finish()


def password_clear():
    """stdin: the current password."""
    given = stdin_lines()
    require_current(given[0] if len(given) == 1 else "")
    remove(SUDOERS)
    run(["usermod", "-p", "!*", "tv"], timeout=20, check=True, error="The password couldn't be removed")
    remove(ADMIN_SET)
    return finish()


COMMANDS = {
    "setup-done": (setup_done,),
    "setup-reset": (setup_reset,),
    "power": (power, "power"),
    "logs": (logs,),
    "ready": (ready,),
    "wifi-connect": (wifi_connect, ssid),
    "wifi-forget": (wifi_forget, ssid),
    "wifi-enable": (wifi_enable, "onoff"),
    "time-zone": (time_zone, "zone"),
    "time-ntp": (time_ntp, "onoff"),
    "locale": (locale, "lang"),
    "keyboard": (keyboard, "layout"),
    "hostname": (hostname, device_name),
    "password-set": (password_set,),
    "password-clear": (password_clear,),
    # The bigger jobs, loaded when they're needed.
    "update-check": ("update:check",),
    "update-apply": ("update:apply",),
    "update-ack": ("update:ack",),
    "install-disks": ("install:list_disks",),
    "install-run": ("install:install", "disk", "disk"),
    "boot-ok": ("health:boot_ok",),
    "rollback-finish": ("health:rollback_finish",),
    "boot-watchdog": ("health:boot_watchdog",),
    "carry": ("health:carry",),
}


def main(argv):
    try:
        fn, *kinds = COMMANDS.get(argv[0] if argv else "", (None,))
        if fn is None or len(kinds) != len(argv) - 1:
            return finish(False, "unknown command")
        if isinstance(fn, str):
            module, _, name = fn.partition(":")
            fn = getattr(importlib.import_module("ctv." + module), name)
        return fn(*[k(a) if callable(k) else arg(k, a) for k, a in zip(kinds, argv[1:])])
    except Fail as e:
        return finish(False, str(e))
    except Exception as e:  # noqa: BLE001 - the reader always gets its final line
        log(repr(e))
        return finish(False, "Something went wrong")
