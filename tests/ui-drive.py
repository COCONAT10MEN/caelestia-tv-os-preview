"""Runs TV mode in KWin's virtual screen, presses what ui-steps.txt says, saves pictures.
   ui-drive.py STEPS OUT       (root: starts every scenario as the tv user)
   ui-drive.py --session       (inside the KWin session)"""
import json, os, re, shutil, subprocess, sys, time

MODE = "/usr/share/caelestia-tv/mode"
BAD = re.compile(r"TypeError|ReferenceError|SyntaxError|is not a type|is not installed|Failed to load|Cannot assign|unavailable|"
                 r"is not a function|Cannot read property|Unable to assign|is not defined|Binding loop|Cannot find|^\s*ERROR|Cannot open")
GRAPHICS = re.compile(r"libEGL|MESA|ZINK|glx")


def parse(path):
    sc = []
    for line in open(path):
        w = line.split("#")[0].split()
        if not w:
            continue
        if w[0] == "scenario":
            sc.append(dict(name=w[1], opts=dict(x.split("=", 1) for x in w[2:]), steps=[]))
        else:
            sc[-1]["steps"].append(w)
    return sc


def session():
    sc = json.loads(os.environ["UI_SCENARIO"])
    out, name = os.environ["UI_OUT"], sc["name"]
    entry = os.environ["XDG_RUNTIME_DIR"] + "/caelestia-tv-mode/root/shell.qml"
    log = open(f"{out}/{name}-drive.log", "w", buffering=1)
    t0 = time.time()
    say = lambda s: print("%6.1f %s" % (time.time() - t0, s), file=log)

    def ipc(*a):
        try:
            r = subprocess.run(["quickshell", "ipc", "-p", entry, "call", *a], capture_output=True, text=True, timeout=20)
        except subprocess.TimeoutExpired:
            return 1, "timeout"
        return r.returncode, (r.stdout + r.stderr).strip()

    subprocess.Popen([os.environ["UI_MODE"] + "/bin/tv-mode", "open"])
    for _ in range(80):
        if ipc("tv", "ping")[0] == 0:
            break
        time.sleep(.25)
    else:
        say("NOT RUNNING: TV mode never answered")
        return 1
    say("running")
    n, dead = 0, False
    for s in sc["steps"]:
        if s[0] == "sleep":
            time.sleep(float(s[1]))
        elif s[0] == "nav":
            for a in s[1:]:
                r = ipc("tv", "nav", a)
                say(f"nav {a} {r[1] if r[0] else ''}")
                time.sleep(.5)
        elif s[0] == "until":   # until WHERE [SECONDS]
            end, w = time.time() + float((s + ["15"])[2]), ""
            while time.time() < end:
                w = ipc("tv", "where")[1]
                if re.fullmatch(s[1], w):
                    break
                time.sleep(.3)
            say(f"until {s[1]}: {'reached' if re.fullmatch(s[1], w) else 'NOT REACHED, at'} {w}")
            time.sleep(1.2)
        elif s[0] == "type":
            say(f"type {ipc('tv', 'type', ' '.join(s[1:]))}")
        elif s[0] == "compile":
            files = sorted(os.path.relpath(os.path.join(d, f), MODE + "/app") for k in ("ui", "screens") for d, _, fs in os.walk(MODE + "/app/" + k) for f in fs if f.endswith(".qml"))
            say("compile: " + ipc("uitest", "compile", ",".join(files))[1])
        elif s[0] == "ipc":
            say(f"{' '.join(s)}: {ipc(*[x.replace("$HOME", os.environ["HOME"]) for x in s[1:]])}")
        elif s[0] == "shot":
            n += 1
            f = f"{out}/{name}-{n:02d}-{s[1]}.png"
            r = ipc("uitest", "grab", f)
            for _ in range(40):
                if os.path.exists(f) and os.path.getsize(f):
                    break
                time.sleep(.1)
            w = ipc("tv", "where")
            say(f"shot {os.path.basename(f)} {r[1]} {'saved' if os.path.exists(f) else 'NO PICTURE'} | {w[1] if w[0] == 0 and 'not found' not in w[1].lower() else ''}")
        if ipc("tv", "ping")[0]:
            say("DIED after " + " ".join(s))
            dead = True
            break
    subprocess.run(["quickshell", "kill", "-p", entry], capture_output=True)
    return 1 if dead else 0


def start(sc, out):
    name, o = sc["name"], sc["opts"]
    home, run = f"/home/tv/{name}", f"/tmp/run-{name}"
    os.makedirs(run, exist_ok=True)
    shutil.copytree("/tmp/media", home)
    conf = dict(showsFolder=home + "/Videos/Shows", moviesFolder=home + "/Videos/Movies", musicFolder=home + "/Music")
    if o.get("toured") == "yes":
        conf.update(toured=True, asked="home,watch,show,music,games,seasonPosters,watchLayout,detailsSide,homeCovers", recapTeaser=False)
    else:
        conf = {}
    v = re.search(r'version: "([^"]+)"', open(MODE + "/app/services/WhatsNew.qml").read())
    if v and conf:
        conf["seenVersion"] = v.group(1)
    if conf:
        os.makedirs(home + "/.config/caelestia")
        json.dump(conf, open(home + "/.config/caelestia/tv-mode.json", "w"))
    fake = MODE + "/tools/fake-tv-system.py"
    mode = MODE
    if o.get("tracker") == "no":   # without the window tracker (helpers/windows.py and its KWin script)
        mode = f"/tmp/mode-{name}"
        shutil.copytree(MODE, mode)
        open(mode + "/helpers/windows.py", "w").write("import sys\nsys.stdin.read()\n")
    env = dict(HOME=home, USER="tv", LOGNAME="tv", PATH="/usr/bin", LANG="C.UTF-8", XDG_RUNTIME_DIR=run, TV_OS="1",
               QT_WAYLAND_FRAME_CALLBACK_TIMEOUT="-1", vblank_mode="0", UI_MODE=mode, TV_PLUGIN_DIR=mode, CAELESTIA_SHELL_DIR="/usr/share/caelestia-tv/shell-parts", TV_SYSTEM_HELPER=fake,
               QML_IMPORT_PATH="/usr/lib/caelestia-tv/qml", LIBGL_ALWAYS_SOFTWARE="1", XDG_SESSION_TYPE="wayland", 
               XDG_CURRENT_DESKTOP="CaelestiaTV", XDG_SESSION_DESKTOP="caelestia-tv", KWIN_WAYLAND_NO_PERMISSION_CHECKS="1", UI_SCENARIO=json.dumps(sc), UI_OUT=out, KWIN_FLAGS="--no-kactivities")
    env.update({k: v for k, v in o.items() if k.isupper()})
    subprocess.run(["chown", "-R", "tv", home, run])
    os.chmod(run, 0o700)
    inner = "(pipewire & sleep .3; wireplumber & pipewire-pulse & sleep 1; pactl load-module module-null-sink sink_name=tv) >/dev/null 2>&1; exec kwin_wayland --virtual --width 1366 --height 768 " \
            "--no-lockscreen $KWIN_FLAGS --exit-with-session 'python3 /w/tests/ui-drive.py --session'"
    return subprocess.Popen(["setpriv", "--reuid=tv", "--regid=tv", "--init-groups", "env", "-i", *[f"{k}={v}" for k, v in env.items()],
                             "dbus-run-session", "bash", "-c", inner], stdout=open(f"{out}/{name}-kwin.log", "w"), stderr=subprocess.STDOUT, cwd="/tmp")


def main(steps, out):
    scs = parse(steps)
    procs = [(s, start(s, out)) for s in scs]
    bad = 0
    if any("WAYLAND_DEBUG" in s["opts"] for s in scs):   # looking for a hang: every thread's stack
        subprocess.run(["pacman", "-S", "--noconfirm", "--needed", "gdb", "procps-ng"], stdout=open(out + "/gdb.txt", "w"), stderr=subprocess.STDOUT)
        time.sleep(10)
        subprocess.run(["ps", "axfu"], stdout=open(out + "/ps.txt", "w"))
        for proc in ("quickshell", "kwin_wayland"):
            for pid in subprocess.run(["pgrep", proc], capture_output=True, text=True).stdout.split()[:2]:
                with open(f"{out}/stack-{proc}-{pid}.txt", "w") as f:
                    subprocess.run(["gdb", "-p", pid, "-iex", "set debuginfod enabled off", "-batch", "-ex", "thread apply all bt 25"], stdout=f, stderr=subprocess.STDOUT, timeout=60)
    summary = open(out + "/summary.txt", "w")
    for s, p in procs:
        n = s["name"]
        try:
            p.wait(300)
        except subprocess.TimeoutExpired:
            p.kill()
        run = f"/tmp/run-{n}/caelestia-tv-mode/tv.log"
        lines = open(run, errors="replace").read().splitlines() if os.path.exists(run) else ["no tv.log"]
        lines = [re.sub(r"\x1b\[[0-9;]*m", "", x) for x in lines]
        open(f"{out}/{n}-tv.log", "w").write("\n".join(lines) + "\n")
        # (Taking everything apart at the end warns about things already gone.)
        end = next((i for i, x in enumerate(lines) if "Exiting due to IPC request" in x), len(lines))
        lines = lines[:end]
        count = {}
        for x in lines:
            if re.search(r"WARN|ERROR|CRIT|FATAL", x) or BAD.search(x):
                k = re.sub(r"^\s*(\S+ )?\s*(?=WARN|ERROR)", "", x)
                count[k] = count.get(k, 0) + 1
        real = {k: c for k, c in count.items() if BAD.search(k) and not GRAPHICS.search(k)}
        d = f"{out}/{n}-drive.log"
        drive = open(d).read() if os.path.exists(d) else "NOT RUNNING: no session (see kwin.log)\n"
        txt = f"##### {n}: {len(real)} errors, {len(count) - len(real)} other warnings\n"
        txt += drive + "--- errors\n" + "".join(f"{c}x {k}\n" for k, c in real.items())
        txt += "--- other warnings\n" + "".join(f"{c}x {k}\n" for k, c in count.items() if k not in real) + "\n"
        summary.write(txt)
        print(txt, flush=True)
        if real or "NOT RUNNING" in drive or "DIED" in drive or "NO PICTURE" in drive or "NOT REACHED" in drive or "BROKEN" in drive:
            bad = 1
    return bad


sys.exit(session() if sys.argv[1] == "--session" else main(sys.argv[1], sys.argv[2]))
