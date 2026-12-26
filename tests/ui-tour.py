#!/usr/bin/env python3
"""Walk the whole of Caelestia TV in the test machine, with a keyboard, as a person would.

    ui-tour.py ISO OUT [--uefi]

Boots the ISO, goes through the first setup, opens every page there is, plays a video,
opens a terminal, kills TV mode to see it come back, and powers the machine off. Every
stage is a picture in OUT (tour-NN-<name>.png). After each move the test asks TV mode
where it is (IPC `tv where`); a wrong place is a failure that says what was expected,
what was there and which picture shows it, and the walk carries on from Home.

What the pages are called (`where`) and which keys go where is all in the tables below:
when a page is renamed or a row moves, that's the only place to change.

With tesseract installed the pictures are read too (the Games tab has to *say* there are
no games); without it that part is skipped, and said so.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time
import traceback

from vm import VM

PIN, WRONG_PIN = "2580", "1111"
TV_NAME, HOSTNAME, PROFILE = "Tour TV", "tour-tv", "Tester"
BUDGET = 9.5 * 60          # seconds for everything, then it stops with what it has
MEMORY_LIMIT = 2000        # MB in use at Home (the first target has 4 GB)
MODE = "/usr/share/caelestia-tv/mode"
MOVIE = "/home/tv/Videos/Tour Test (2026).mp4"

# ------------------------------------------------ what `where` says, page by page (regex)

PLACES = {
    "boot": "boot", "home": "home", "games": "tab:games", "watch": "tab:watch", "music": "tab:music", "search": "tab:search",
    "picker": "profiles", "menu": "quickmenu", "power": "leave", "settings": "settings:.*", "system": "settings:system",
    "details": "details", "player": "player",
}

# The first setup: (picture, place, keys, has to be seen). Pages come in whatever order
# they come. Besides key names, the keys can say:
#   "=text" types over what's there and saves it       "#1234" types digits
#   "!name" takes a picture                            "@place" waits to get there
#   "?"     goes on only if still on this page         "~2"    waits 2 seconds
SETUP = [
    # Install is first: a look at it (it says install:looking until the disks are read),
    # then Try it.
    ("welcome", "setup:welcome", ["ret", "@install:disk", "!install-disk", "esc", "@setup:welcome", "down", "ret"], True),
    ("language", "setup:language", ["ret"], True),
    # Not asked when wired. Skip is the last row.
    ("wifi", "setup:wifi", ["pgdn", "pgdn", "ret"], False),
    # "No, pick where I am": the part of the world, the city (what it is now), then "Yes".
    # (That row opens once the list of zones is in.)
    ("time-zone", "setup:zone", ["~2", "down", "ret", "?", "!setup-zone-region", "ret", "?", "!setup-zone-city", "ret", "?", "up", "?", "ret"], True),
    # "Type a name" is the last row.
    ("tv-name", "setup:name", ["pgdn", "ret", "?", "!setup-tv-name-typing", "=" + TV_NAME], True),
    ("profile", "setup:profile", ["=" + PROFILE], True),
    # An icon, then Continue.
    ("picture", "setup:picture", ["up", "right", "ret", "!setup-picture-icon", "down", "down", "ret"], True),
    ("pin", "setup:pin", ["down", "ret", "?", "!setup-pin-pad", "#" + PIN, "?", "!setup-pin-again", "#" + PIN], True),
    ("done", "setup:done", ["ret"], True),
    ("tour", "tour", ["ret"], True),
    ("choice", "choicepopup", ["ret"], False),
    # Only if a new TV asks after all: its folders have defaults.
    ("folders", "folders", ["ret"], False),
    ("folder", "filepicker", ["x"], False),
    ("whats-new", "whatsnew", ["ret"], False),
    ("picker", "profiles", ["ret", "#" + PIN], False),
]

# Settings -> System: its rows, top to bottom (what `where` says after "system:").
SYSTEM = ["install", "wifi", "bluetooth", "screen", "sound", "time", "updates", "power", "about", "advanced"]
# On the Advanced page: Open a terminal, admin password, (take it away: passed over until
# one is set), System log, Set up again.
LOGS = ["down", "down", "ret"]
TERMINAL = ["ret"]

# Settings' own tabs, in order, that have to be there.
SETTINGS_TABS = ["tv", "profile", "look", "watch", "plugins", "music", "search", "leave"]


class Stop(Exception):
    """No point in going on (the machine stopped, or the time is up)."""


def words(picture):
    """What a picture says, or None when there's nothing to read it with."""
    if not shutil.which("tesseract"):
        return None
    r = subprocess.run(["tesseract", picture, "-", "--psm", "11"], capture_output=True, text=True)
    return " ".join(r.stdout.split()).replace("’", "'") if r.returncode == 0 else None


class Tour:
    def __init__(self, vm):
        self.vm = vm
        self.end = time.time() + BUDGET
        self.failed = []
        self.passed = []
        self.last = ""          # the last picture

    # -------------------------------------------------------------------- looking

    def shot(self, name):
        self.last = self.vm.shot(name)
        return self.last

    def where(self):
        code, out = self.vm.ipc("where")
        if code == 0:
            return out.strip().splitlines()[-1].strip() if out.strip() else ""
        return "? (%s)" % " ".join(out.split())[:160]

    def at(self, place, now=None):
        return re.fullmatch(PLACES.get(place, place), self.where() if now is None else now)

    def see(self, place, timeout=8, name=None, settle=0.7):
        """Wait until TV mode is at `place`, give the page a moment, take its picture."""
        end, now = time.time() + timeout, ""
        while True:
            now = self.where()
            if self.at(place, now):
                break
            if time.time() > end:
                self.shot("wrong-" + (name or place).replace(":", "-"))
                raise AssertionError("expected to be at “%s” (%s), but TV mode is at “%s”" % (name or place, PLACES.get(place, place), now))
            self.alive()
            time.sleep(0.25)
        if name:
            time.sleep(settle)
            self.shot(name)
        return now

    def says(self, text, hard=True, picture=None):
        got = words(picture or self.last)
        if got is None:
            self.vm.say("(no tesseract: not checked that the picture says “%s”)" % text)
            return
        ok = re.sub(r"\W", "", text).lower() in re.sub(r"\W", "", got).lower()
        self.vm.say("the picture %s “%s”" % ("says" if ok else "doesn't say", text))
        if not ok and hard:
            raise AssertionError("the screen doesn't say “%s”; it reads: %s" % (text, got[:300]))

    def alive(self):
        if self.vm.p.poll() is not None:
            raise Stop("the machine stopped")
        if time.time() > self.end:
            raise Stop("out of time (%d s for everything)" % BUDGET)

    # -------------------------------------------------------------------- pressing

    def press(self, *keys, wait=0.4, page=None):
        for k in keys:
            self.alive()
            if k == "?":
                # (A page still sliding in counts: a moment first.)
                time.sleep(0.6)
                if not self.at(page):
                    return
            elif len(k) == 1 or k[0] not in "=#!@~":
                self.vm.key(k, wait=wait)
            elif k[0] == "=":
                self.type(["backspace"] * 20)
                self.write(k[1:])
                self.vm.key("ret", wait=wait)
            elif k[0] == "#":
                time.sleep(0.5)
                self.vm.key(*k[1:], wait=0.25)
            elif k[0] == "~":
                time.sleep(float(k[1:]))
            elif k[0] == "!":
                time.sleep(0.6)
                self.shot(k[1:])
            elif k[0] == "@":
                self.see(k[1:])
                time.sleep(0.5)

    def type(self, keys):
        """Fast, but each key let go before the next one goes down."""
        for k in keys:
            r = self.vm.q("send-key", keys=[{"type": "qcode", "data": x} for x in k.split("+")], **{"hold-time": 20})
            assert "error" not in r, "the test pressed a key that isn't one: %s (%s)" % (k, r)
            time.sleep(0.14 if "+" in k else 0.08)

    def write(self, text):
        other = {" ": "spc", "-": "minus", ".": "dot", "/": "slash", ";": "semicolon", "\n": "ret"}
        self.type([other.get(c) or ("shift+" + c.lower() if c.isupper() else c) for c in text])

    def hold(self, key, ms):
        self.vm.q("send-key", keys=[{"type": "qcode", "data": key}], **{"hold-time": ms})
        time.sleep(ms / 1000 + 0.3)

    def go_home(self):
        """From anywhere: Back until nothing is open, then the Home tab."""
        for _ in range(12):
            now = self.where()
            if self.at("home", now):
                return
            self.alive()
            if self.at("boot", now) or now.startswith("?"):
                time.sleep(1)
            elif self.at("picker", now):
                self.press("ret", "#" + PIN)
                time.sleep(1)
            elif now.startswith("tab:"):
                # Back goes to the bar, and from the bar to Home.
                self.press("esc", "esc", wait=0.5)
            elif re.match("setup|choice|tour|folders|filepicker|whatsnew", now):
                self.answer(3)
            else:
                self.press("esc", wait=0.8)
        raise AssertionError("couldn't get back to Home: TV mode is at “%s”" % self.where())

    # -------------------------------------------------------------------- steps

    def step(self, name, do, again=True, home=True):
        """One part of the walk, from Home. When it fails the rest goes on."""
        self.vm.say("==", name)
        bad = set(self.vm.qml_errors())
        try:
            self.alive()
            if home:
                self.go_home()
            do()
            self.passed.append(name)
        except Stop:
            raise
        except Exception as e:
            if not isinstance(e, AssertionError):
                traceback.print_exc()
            self.fail(name, "%s [%s]" % (e or type(e).__name__, os.path.basename(self.last)))
            if again:
                try:
                    self.go_home()
                except AssertionError as e:
                    # Stuck on something: TV mode itself starts again, and the walk with it.
                    self.vm.say(str(e), "- starting TV mode again")
                    self.kill()
                    try:
                        self.go_home()
                    except AssertionError as e:
                        raise Stop(str(e))
        for l in self.vm.qml_errors():
            if l not in bad:
                self.vm.say("QML error during “%s”:" % name, l)

    def fail(self, name, why):
        self.failed.append("%s: %s" % (name, why))
        self.vm.say("FAILED", self.failed[-1])

    # -------------------------------------------------------------------- the walk

    def boot(self):
        for t in (3, 3, 4):
            time.sleep(t)
            self.shot("boot-splash")
        end = time.time() + 150
        while self.vm.ipc("ping")[1] != "pong":
            if time.time() > end:
                self.shot("no-tv-mode")
                raise Stop("TV mode didn't start: " + self.vm.sh("systemctl status greetd --no-pager | tail -15; journalctl -b --no-pager -p warning | tail -30", 20)[1])
            self.alive()
            time.sleep(0.4)
        # The boot animation: about 3 seconds.
        self.shot("boot-animation")
        time.sleep(1)
        self.shot("boot-animation")
        end = time.time() + 25
        while self.at("boot"):
            assert time.time() < end, "the boot animation never ended"
            time.sleep(0.3)

    def answer(self, limit):
        """Answer up to `limit` pages of SETUP; the names of the ones seen. A page that
        doesn't go away after its keys is pressed on twice more, then it's stuck."""
        seen, tries, was, idle = [], 0, "", 0
        while limit > 0:
            self.alive()
            now = self.where()
            page = next((p for p in SETUP if re.fullmatch(p[1], now)), None)
            if not page:
                # (Between two pages Home may show for a moment.)
                idle += 1
                if idle > 6:
                    return seen
                time.sleep(0.4)
                continue
            idle, limit = 0, limit - 1
            tries = tries + 1 if now == was and page[0] not in ("tour", "choice") else 0
            was = now
            assert tries < 4, "stuck at “%s”: %s changes nothing" % (now, page[2])
            if page[0] not in seen:
                seen.append(page[0])
            time.sleep(0.7)
            self.shot(("" if page[0] in ("tour", "choice", "picker", "whats-new") else "setup-") + page[0] + ("-again" if tries else ""))
            self.press(*page[2], page=page[1])
            time.sleep(0.8)
        return seen

    def setup(self):
        now = self.where()
        assert now.startswith("setup:"), "a new TV should start with the setup, but TV mode is at “%s”" % now
        seen = self.answer(60)
        self.vm.say("setup pages:", ", ".join(seen))
        missing = [p[0] for p in SETUP if p[3] and p[0] not in seen]
        asked = [p for p in ("folders",) if p in seen]
        self.see("home", name="home-after-setup")
        code, out = self.vm.tv("caelestia-tv-system info", 20)
        self.vm.say("info:", out)
        info = json.loads(out.splitlines()[-1]) if code == 0 else {}
        assert not missing, "the setup never showed: " + ", ".join(missing)
        assert info.get("setupDone"), "the setup ended but isn't marked done: " + out
        # The name as typed is what the TV shows; the network gets one made from it.
        assert info.get("hostname") == TV_NAME, "the TV's name is “%s”, not “%s”" % (info.get("hostname"), TV_NAME)
        network = self.vm.sh("cat /etc/hostname; uname -n")[1].split()
        assert network == [HOSTNAME] * 2, "the network name is %s, not “%s”" % (network, HOSTNAME)
        profiles = json.loads(self.vm.tv("cat ~/.local/share/caelestia-tv-mode/profiles.json")[1] or "{}")
        self.vm.say("profiles:", profiles)
        assert PROFILE in json.dumps(profiles) or PROFILE in self.vm.tv("cat ~/.config/caelestia/tv-mode.json")[1], "the profile's name wasn't kept"
        assert '"locked": true' in json.dumps(profiles).lower(), "the profile has no PIN"
        assert not asked, "a new TV asks for folders nobody has yet (they should have defaults)"

    def video_file(self):
        """A little film in the library, as if it had been added before."""
        entry = {"items": [{"id": "movie:tour-test", "kind": "movie", "title": "Tour Test", "year": 2026, "description": "A test picture and a tone.",
                            "genres": [], "cover": "", "backdrop": "", "runtime": 60, "source": "local", "path": MOVIE}], "review": [], "ignored": []}
        code, out = self.vm.tv("mkdir -p ~/Videos ~/.local/share/caelestia-tv-mode && ffmpeg -v error -y -f lavfi -i testsrc2=size=1280x720:rate=30,hue=H=t "
                               "-f lavfi -i sine=440 -t 60 -c:v libx264 -preset ultrafast -pix_fmt yuv420p -c:a aac '%s' && "
                               "cat > ~/.local/share/caelestia-tv-mode/media.json <<'E'\n%s\nE" % (MOVIE, json.dumps(entry)), 60)
        assert code == 0, "couldn't make the test video: " + out

    PROCESS = "pgrep -o -f '[ ]-n -p .*caelestia-tv-mode/root/shell.qml'"

    def kill(self):
        """TV mode dies; it has to be another process that answers afterwards."""
        old = self.vm.sh(self.PROCESS)[1]
        self.vm.sh("kill -9 " + old)
        end = time.time() + 40
        while True:
            pid = self.vm.sh(self.PROCESS)[1]
            if pid and pid != old and self.vm.ipc("ping")[1] == "pong":
                break
            if time.time() > end:
                self.shot("not-back")
                raise AssertionError("TV mode was killed (process %s) and didn't come back in 40 s (now: “%s”)" % (old, pid))
            self.alive()
            time.sleep(0.5)
        self.vm.say("TV mode is back: process %s, was %s, after %.0f s" % (pid, old, time.time() - end + 40))

    def crash(self):
        self.kill()
        self.shot("back-after-crash")
        self.see("picker", 25, "picker")

    def pin(self):
        if not self.at("picker"):
            self.kill()
            self.see("picker", 25, "picker")
        self.press("ret", wait=0.8)
        self.shot("picker-pin")
        self.press("#" + WRONG_PIN)
        time.sleep(1.5)
        self.shot("picker-pin-wrong")
        assert self.at("picker"), "a wrong PIN got in: TV mode is at “%s”" % self.where()
        self.says("That's not it", hard=False)
        self.press("#" + PIN)
        self.see("home", 8, "home", settle=1.5)

    def memory(self):
        out = self.vm.sh("free -m; echo; ps -eo rss,comm --sort=-rss | head -12; echo; awk '/MemTotal/{t=$2}/MemAvailable/{a=$2}END{print int((t-a)/1024)}' /proc/meminfo")[1]
        print(out)
        used = int(out.split()[-1])
        self.vm.say("memory in use at Home: %d MB (at most %d)" % (used, MEMORY_LIMIT))
        assert used <= MEMORY_LIMIT, "%d MB in use at Home, more than %d" % (used, MEMORY_LIMIT)

    def tab(self, name):
        # Tab goes: you (Home), Watch, Music, Search, Games, and round again.
        def do():
            for _ in range(6):
                if self.at(name):
                    break
                self.press("tab", wait=0.6)
            self.see(name, 4, "tab-" + name, settle=1.6)
        return do

    def games(self):
        self.tab("games")()
        self.says("Games aren't available on this device")
        out = self.vm.tv("python3 -I %s/helpers/library.py present" % MODE)[1]
        assert json.loads(out.splitlines()[-1])["present"] is False, "TV mode thinks there's a game launcher: " + out
        # Nothing to land on there, and no dead end.
        self.press("down", "up", "ret")
        assert self.at("games"), "the empty Games tab went to “%s”" % self.where()

    def plugins(self):
        code, out = self.vm.tv("python3 -I %s/helpers/sources.py list" % MODE, 30)
        self.vm.say("plugins:", out[:600])
        self.tab("watch")()
        # All, TV shows, Movies, Continue watching, then a tab per plugin.
        self.press(*["pgdn"] * 3, wait=0.3)
        for name in ("plugin-1", "plugin-2"):
            self.press("pgdn")
            time.sleep(3)
            self.shot("watch-" + name)
            assert self.at("watch"), "a plugin's tab went to “%s”" % self.where()
        self.press("pgdn")
        for p in ("sweetfox", "wco"):
            assert p in out.lower(), "%s isn't among the plugins: %s" % (p, out[:300])

    def video(self):
        self.tab("watch")()
        # Round the kinds and back to All: the focus is on that row now, the film under it.
        self.press("pgdn", "pgup", "down", wait=0.6)
        self.shot("watch-film")
        self.press("ret")
        self.see("details", name="film-details")
        self.press("ret")
        self.see("player", 8)
        time.sleep(4)
        self.shot("video")
        assert self.vm.ipc("playing")[1] == "true", "the player opened but nothing plays"
        mpv = self.vm.sh("pgrep -a -x mpv")[1]
        assert not mpv, "the video plays in plain mpv, not in TV mode: " + mpv
        maps = self.vm.sh("grep -o -m1 '/.*/TvMpv/.*' /proc/$(%s)/maps" % self.PROCESS)[1]
        assert maps, "TV mode plays without its own player module (TvMpv)"
        self.vm.say("player module:", maps)
        a = self.pixels()
        time.sleep(1.5)
        b = self.pixels()
        moved = sum(x != y for x, y in zip(a, b)) / max(1, len(a))
        self.vm.say("%.0f%% of the picture changed in 1.5 s" % (moved * 100))
        assert max(a, default=0) > 40, "the video is black"
        assert moved > 0.03, "the video stands still"
        self.press("spc", wait=1.2)
        self.shot("video-paused")
        for _ in range(8):
            at = self.vm.tv("cat ~/.local/share/caelestia-tv-mode/history*.json")[1]
            if '"movie:tour-test"' in at:
                break
            time.sleep(1)
        self.vm.say("history:", at[:300])
        assert '"movie:tour-test"' in at, "where the video stopped wasn't kept"
        self.press("esc")
        self.see("details", name="after-video")
        assert self.vm.ipc("playing")[1] == "false", "the video still plays after leaving it"

    def pixels(self):
        """A coarse look at the middle of the screen (every 16th pixel)."""
        f = os.path.join(self.vm.dir, "frame.ppm")
        self.vm.q("screendump", filename=f, format="ppm")
        data = open(f, "rb").read()
        m = re.match(rb"P6\s+(\d+)\s+(\d+)\s+255\s", data)
        w, h, at = int(m[1]), int(m[2]), m.end()
        return [data[at + 3 * (y * w + x) + 1] for y in range(h // 5, h * 3 // 5, 16) for x in range(w // 10, w * 9 // 10, 16)]

    # ------------------------------------------------------ the menu, Settings, Power

    def menu(self):
        self.press("q")
        self.see("menu", name="menu")

    def open_settings(self):
        self.menu()
        # Power is last, Settings right above it.
        self.press(*["down"] * 12, wait=0.12)
        self.press("up", "ret")
        self.see("settings", settle=1)

    def settings(self):
        self.open_settings()
        seen = []
        for _ in range(14):
            now = self.see("settings")
            tab = now.split(":")[1]
            if tab in seen:
                break
            seen.append(tab)
            time.sleep(0.5)
            self.shot("settings-" + tab)
            if tab == "plugins":
                self.says("SweetFox", hard=False)
                self.says("WCO", hard=False)
            self.press("tab")
        self.vm.say("Settings has:", ", ".join(seen))
        missing = [t for t in SETTINGS_TABS + ["system"] if t not in seen]
        assert not missing, "Settings has no " + ", ".join(missing)

    def open_system(self):
        if not self.at("settings"):
            self.open_settings()
        for _ in range(14):
            if self.at("system"):
                time.sleep(0.6)
                return
            self.press("tab")
        raise AssertionError("Settings has no System tab")

    def system_page(self, name, back=True):
        def do():
            self.open_system()
            self.press(*["down"] * SYSTEM.index(name), wait=0.2)
            self.press("ret")
            # (Lists fill in from the system a moment later.)
            self.see("install:disk" if name == "install" else "system:" + name, 6, "system-" + name, settle=2)
            if back:
                self.press("esc")
                self.see("system", 5)
        return do

    def logs(self):
        self.system_page("advanced", back=False)()
        self.press(*LOGS, wait=0.25)
        self.see("system:logs", 6, "system-logs", settle=1.5)
        self.press("esc")
        self.see("system:advanced", 5)

    def power_menu(self):
        # Holding Back is the way out everywhere; here it asks sleep, restart or power off.
        self.hold("esc", 1300)
        self.see("power", name="power-menu")
        self.press("esc")
        time.sleep(0.6)
        assert not self.at("power"), "Back doesn't close the Power menu"
        self.go_home()
        self.menu()
        self.press(*["down"] * 12, wait=0.12)
        self.press("ret")
        self.see("power", name="power-from-the-menu")
        self.press("esc", wait=0.8)

    def terminal(self):
        self.system_page("advanced", back=False)()
        self.press(*TERMINAL)
        self.vm.until("the terminal is open", lambda: self.vm.sh("pgrep -x foot")[1], 12, 0.5)
        time.sleep(2)
        # Typed blind, as anyone would: it only gets there when the terminal is really in front.
        self.write("uname -sr; id -un; touch /tmp/tour-typed\n")
        time.sleep(1.5)
        self.shot("terminal")
        assert self.vm.sh("test -e /tmp/tour-typed")[0] == 0, "the terminal opened, but typing doesn't reach it (TV mode is at “%s”)" % self.where()
        self.write("exit\n")
        self.vm.until("the terminal closed", lambda: not self.vm.sh("pgrep -x foot")[1], 8, 0.5)
        # (TV mode waits 1.5 s, in case another window follows.)
        time.sleep(2.5)
        self.shot("terminal-closed")
        # And the keyboard is TV mode's again.
        now = self.where()
        self.press("esc", wait=1)
        assert self.where() != now, "after the terminal closed TV mode doesn't hear the keyboard (still at “%s”)" % now

    def console(self):
        """Ctrl+Alt+F2: a plain text login, and back."""
        tv = self.vm.sh("fgconsole")[1]
        self.press("ctrl+alt+f2", wait=3)
        self.shot("text-login")
        on = self.vm.sh("fgconsole; systemctl is-active getty@tty2 autovt@tty2")[1].split()
        self.press("ctrl+alt+f" + (tv if tv.isdigit() else "1"), wait=3)
        self.shot("back-from-text-login")
        back = self.vm.sh("fgconsole")[1]
        assert on[:1] == ["2"], "Ctrl+Alt+F2 didn't switch to the text login (console %s)" % on
        assert "active" in on, "there's no login on the second console: %s" % on
        assert back == tv, "couldn't get back to TV mode's console (%s, not %s)" % (back, tv)
        self.menu()
        self.press("esc", wait=0.8)

    def off(self):
        self.hold("esc", 1300)
        self.see("power")
        # Sleep, Restart, Power off.
        self.press("down", "down")
        self.shot("power-off")
        self.press("ret")
        end = time.time() + 60
        while self.vm.p.poll() is None:
            if time.time() > end:
                self.shot("still-on")
                raise AssertionError("Power off didn't turn the machine off in 60 s")
            time.sleep(0.5)
        self.vm.say("the machine turned itself off")

    def walk(self):
        self.step("boot", self.boot, again=False, home=False)
        self.step("first setup", self.setup, home=False)
        self.step("a video for the library", self.video_file)
        self.step("TV mode killed, and back", self.crash, again=False, home=False)
        self.step("who's watching: PIN", self.pin, home=False)
        self.step("memory", self.memory)
        for t in ("music", "search"):
            self.step(t + " tab", self.tab(t))
        self.step("games tab", self.games)
        self.step("plugins in Watch", self.plugins)
        self.step("a video", self.video)
        self.step("Settings", self.settings)
        for name in SYSTEM:
            self.step("System: " + name, self.system_page(name))
        self.step("System: the log", self.logs)
        self.step("a terminal", self.terminal)
        self.step("a text login", self.console)
        self.step("Power menu", self.power_menu)
        self.step("power off", self.off, again=False)


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    iso, out = args
    vm = VM("tour", out, iso=iso, uefi="--uefi" in sys.argv)
    tour = Tour(vm)
    try:
        tour.walk()
    except Stop as e:
        tour.fail("stopped", str(e))
    except Exception as e:
        traceback.print_exc()
        tour.fail("the test itself", "%s: %s" % (type(e).__name__, e))
    finally:
        vm.stop()
    errors = vm.qml_errors()
    print("\n%d parts passed: %s" % (len(tour.passed), ", ".join(tour.passed)))
    for f in tour.failed:
        print("FAILED:", f)
    for l in errors:
        print("QML ERROR:", l)
    vm.say("done in %d s" % (time.time() - vm.start))
    sys.exit(bool(tour.failed or errors))


if __name__ == "__main__":
    main()
