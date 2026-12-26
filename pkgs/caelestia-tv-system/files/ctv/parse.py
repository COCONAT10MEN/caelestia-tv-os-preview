"""Turning the output of the system's own tools into plain data. No side effects."""
import json
import math
import re

ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|[\x01\x02\r]")


def split_terse(line):
    """One line of `nmcli -t`: fields split on ':', with '\\:' and '\\\\' unescaped."""
    out, cur, esc = [], "", False
    for c in line:
        if esc:
            cur += c
            esc = False
        elif c == "\\":
            esc = True
        elif c == ":":
            out.append(cur)
            cur = ""
        else:
            cur += c
    return out + [cur]


def wifi_list(text, saved=()):
    """`nmcli -t -f IN-USE,SIGNAL,SECURITY,SSID device wifi list`: one entry per name."""
    best = {}
    for line in text.splitlines():
        f = split_terse(line)
        if len(f) < 4 or not f[3]:
            continue
        name = f[3]
        n = {"ssid": name, "signal": max(0, min(100, int(f[1]) if f[1].isdigit() else 0)),
             "secure": f[2] not in ("", "--"), "connected": f[0] == "*", "saved": name in saved}
        old = best.get(name)
        if old:
            n["connected"] = n["connected"] or old["connected"]
            n["signal"] = max(n["signal"], old["signal"])
        best[name] = n
    return sorted(best.values(), key=lambda n: (not n["connected"], -n["signal"], n["ssid"].lower()))


def wifi_security(text, name):
    """The security words ("WPA2 WPA3") of the strongest network with that name, or None."""
    found = None
    for line in text.splitlines():
        f = split_terse(line)
        if len(f) >= 4 and f[3] == name:
            sig = int(f[1]) if f[1].isdigit() else 0
            if found is None or sig > found[0]:
                found = (sig, "" if f[2] == "--" else f[2])
    return found[1] if found else None


BT_REMOTE = re.compile(r"remote|\brc\b|shield|fire ?tv|roku|chromecast|mi tv|bravia", re.I)
BT_PAD = re.compile(r"controller|gamepad|dualsense|dualshock|xbox|joy-?con|8bitdo|stadia", re.I)


def bt_kind(name, icon):
    if BT_REMOTE.search(name) and not BT_PAD.search(name):
        return "remote"
    if icon == "input-gaming" or BT_PAD.search(name):
        return "controller"
    if icon.startswith("audio"):
        return "audio"
    if icon == "input-keyboard":
        return "keyboard"
    if icon in ("input-mouse", "input-tablet"):
        return "mouse"
    return "other"


def bt_info(text):
    """`bluetoothctl info MAC`, or None when it isn't there."""
    text = ANSI.sub("", text)
    m = re.search(r"^Device ([0-9A-F:]{17})", text, re.M)
    if not m:
        return None
    f = dict(re.findall(r"^\s+([A-Za-z ]+): (.*)$", text, re.M))
    name = f.get("Alias") or f.get("Name") or ""
    return {"mac": m[1], "name": name.strip(), "kind": bt_kind(name, f.get("Icon", "")),
            "paired": f.get("Paired") == "yes", "connected": f.get("Connected") == "yes"}


def bt_has_name(d):
    """Devices without a name are only shown to bluez as their address: not worth listing."""
    return bool(d and d["name"]) and d["name"].replace("-", ":").upper() != d["mac"]


def bt_devices(text):
    """The addresses in `bluetoothctl devices` or a scan's output, in order, once each."""
    return list(dict.fromkeys(re.findall(r"Device ([0-9A-F]{2}(?::[0-9A-F]{2}){5})", ANSI.sub("", text))))


def bt_state(text):
    text = ANSI.sub("", text)
    there = bool(re.search(r"^Controller [0-9A-F:]{17}", text, re.M))
    return {"available": there, "enabled": there and bool(re.search(r"^\s+Powered: yes", text, re.M))}


def _hz(v):
    r = round(float(v or 0), 2)
    return int(r) if r == int(r) else r


def displays(text):
    """`kscreen-doctor -j`. Modes carry their id too (for `set`)."""
    start = text.find("{")
    data = json.loads(text[start:]) if start >= 0 else {}
    outs = []
    for o in data.get("outputs", []):
        modes, current, seen = [], None, set()
        for m in o.get("modes", []):
            size = m.get("size") or {}
            e = {"w": size.get("width", 0), "h": size.get("height", 0), "hz": _hz(m.get("refreshRate"))}
            if str(m.get("id")) == str(o.get("currentModeId")):
                current = dict(e)
            key = (e["w"], e["h"], e["hz"])
            if key not in seen:
                seen.add(key)
                modes.append(dict(e, id=str(m.get("id"))))
        modes.sort(key=lambda m: (-m["w"] * m["h"], -m["hz"]))
        outs.append({"name": o.get("name", ""), "connected": bool(o.get("connected")),
                     "current": current, "modes": modes, "scale": o.get("scale", 1)})
    return outs


def pick_mode(modes, want):
    """The id of the mode nearest to "WxH@HZ" (within 1 Hz), or None."""
    size, _, hz = want.partition("@")
    w, h = (int(x) for x in size.split("x"))
    near = [m for m in modes if m["w"] == w and m["h"] == h and abs(m["hz"] - float(hz)) <= 1]
    return min(near, key=lambda m: abs(m["hz"] - float(hz)))["id"] if near else None


def sound_kind(name, desc="", ports=""):
    s = f"{name} {ports}".lower()
    if "bluez" in s:
        return "bluetooth"
    if "hdmi" in s or "displayport" in s or "hdmi" in desc.lower():
        return "hdmi"
    if "headphone" in s or "headset" in s:
        return "headphones"
    if "analog" in s or "speaker" in s:
        return "speakers"
    return "other"


def sound_outputs(sinks_json, cards_json, default):
    """The outputs in `pactl -f json list sinks`, plus HDMI outputs a sound card has but isn't
    set to now (a laptop's TV plug: another profile of the same card). Those have the id
    "<card>|<profile>"."""
    out = []
    for s in json.loads(sinks_json or "[]"):
        name = s.get("name", "")
        if name == "auto_null" or (s.get("properties") or {}).get("node.virtual") == "true":
            continue
        out.append({"id": name, "name": s.get("description") or name,
                    "kind": sound_kind(name, s.get("description") or "", s.get("active_port") or ""),
                    "default": name == default})
    for c in json.loads(cards_json or "[]"):
        profiles = c.get("profiles") or {}
        active = c.get("active_profile", "")
        if ":hdmi" in active:
            others = [p for p in profiles if p.startswith("output:analog-stereo")]
        else:
            others = [p for p in profiles if p.startswith("output:hdmi")]
        # Only the plain stereo/surround ones that are plugged in, best first; one per plug.
        plugs = {}
        for p in others:
            v = profiles[p] if isinstance(profiles[p], dict) else {}
            if not v.get("available") or "+input:" in p:
                continue
            plug = re.sub(r"(hdmi-)(?:stereo|surround\d*|dts\S*)", r"\1", p)
            if plug not in plugs or v.get("priority", 0) > plugs[plug][0]:
                plugs[plug] = (v.get("priority", 0), p, v.get("description") or p)
        for _, p, desc in plugs.values():
            out.append({"id": f"{c.get('name', '')}|{p}", "name": re.sub(r"\s+Output$", "", desc),
                        "kind": sound_kind(p, desc), "default": False})
    return out


def packages(text):
    """`pacman --print-format "%r %n %v %s"`: what an update would install."""
    out = []
    for line in text.splitlines():
        f = line.split(" ")
        if len(f) == 4 and f[3].isdigit():
            out.append({"repo": f[0], "name": f[1], "version": f[2], "size": int(f[3])})
    return out


def ram_text(kb):
    """Installed memory as printed on the box: the kernel keeps some, so round up."""
    gb = math.ceil(kb / 1024 / 1024 * 2) / 2
    if gb > 3:
        gb = math.ceil(gb)
    return f"{gb:g} GB"


def disks(lsblk_json, boot_disks=()):
    """`lsblk -J -b -o PATH,TYPE,SIZE,MODEL,RM,RO,TRAN`: disks one could install on."""
    out = []
    for d in json.loads(lsblk_json or "{}").get("blockdevices", []):
        path = d.get("path") or ""
        if (d.get("type") != "disk" or d.get("ro") or path in boot_disks
                or re.match(r"/dev/(loop|zram|ram|sr|fd|md|dm-|mmcblk\d+boot|mmcblk\d+rpmb)", path)
                or int(d.get("size") or 0) == 0):
            continue
        out.append({"path": path, "model": (d.get("model") or "Disk").strip(),
                    "sizeGB": round(int(d["size"]) / 1e9), "removable": bool(d.get("rm")) or d.get("tran") == "usb",
                    "isBootMedium": False})
    return out
