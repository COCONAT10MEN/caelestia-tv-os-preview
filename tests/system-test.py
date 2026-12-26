#!/usr/bin/env python3
"""Install Caelestia TV OS on an empty disk, update it, and break it on purpose:

    system-test.py SCENARIO ISO OUT [--update out/update] [--disk IMAGE]

Every scenario stands alone, so CI runs them side by side. Pictures of every stage, the
journal, the serial port and the helper's own output go to OUT. --disk keeps the installed
disk in IMAGE and uses it again next time (for working on the tests).
"""
import argparse
import http.server
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback

from vm import VM, _q

HELPER = "caelestia-tv-system"
DISK_MODEL = "TV-TEST-DISK"
KEEP = "/home/tv/Videos/keep me.txt"
RELEASE = "/usr/lib/caelestia-tv/release.json"
TOP = "/run/ctv-test-top"            # the top of the btrfs disk, where the subvolumes are
BUDGET = 25 * 60                     # the last resort; every wait has its own, shorter limit


def tail(path, n):
    try:
        with open(path, errors="replace") as f:
            return "\n".join(f.read().splitlines()[-n:])
    except OSError as e:
        return str(e)


def check(ok, what, detail=""):
    if not ok:
        raise AssertionError(what + (": " + str(detail)[-1500:] if detail not in ("", None) else ""))


class TV(VM):
    """The test machine, plus what a person (and Caelestia TV) would do with it."""

    def __init__(self, *a, **k):
        self.resets = 0
        self.jobs = 0
        self.reset_at = 0
        super().__init__(*a, **k)

    # --- the machine

    def q(self, cmd, **args):
        """As VM.q, but keeps count of the times the machine restarted."""
        self.qf.write(json.dumps({"execute": cmd, "arguments": args}).encode() + b"\n")
        while True:
            l = self.qf.readline()
            if not l:
                raise ConnectionError("qemu closed its control connection")
            r = json.loads(l)
            if r.get("event") == "RESET":
                # SeaBIOS answers a reset with one more of its own, 0.1 s later, before it starts
                # anything. That's the same start; a real next one takes many seconds.
                at = r["timestamp"]["seconds"] + r["timestamp"]["microseconds"] / 1e6
                if at - self.reset_at > 2:
                    self.resets += 1
                self.reset_at = at
            if "return" in r or "error" in r:
                return r

    def cable(self, on):
        self.q("set_link", name="n", up=on)
        self.say("network cable", "in" if on else "OUT")

    def pull_the_plug(self):
        self.say("power cut")
        self.q("system_reset")

    def boot_id(self):
        s, o = self.sh("cat /proc/sys/kernel/random/boot_id", 5)
        return o if s == 0 else None

    def new_boot(self, old, timeout=120):
        """Wait until Linux runs again after a restart (not still, or never, the old one)."""
        return self.until("Linux started again", lambda: (lambda b: b if b and b != old else None)(self.boot_id()), timeout)

    def power(self, what):
        """Restart or switch off through the helper; what it says is only seen if it refuses."""
        job = self.begin("power " + what)
        time.sleep(3)
        try:
            code, lines, o = self.output(job)
        except OSError:
            return
        check(code in (0, None), "`power %s` failed" % what, o)

    def restart(self, label, timeout=150):
        old = self.boot_id()
        self.power("reboot")
        self.new_boot(old, timeout)
        self.ready(120)
        time.sleep(3)
        self.shot(label)

    def off(self):
        self.shot("before-power-off")
        self.power("off")
        try:
            self.wait_exit(90)
        except subprocess.TimeoutExpired:
            raise AssertionError("power off: the machine was still on after 90s")
        self.say("ok: powered off")

    def root(self, script, timeout=60):
        """Run as root; it has to work."""
        s, o = self.sh(script, timeout)
        check(s == 0, "in the machine, `%s` gave %s" % (script.splitlines()[0][:90], s), o)
        return o

    # --- the helper, called the way Caelestia TV calls it

    def begin(self, args, env=""):
        """Start the helper as the TV user, in the user's own systemd, which belongs to the
        screen's session (so polkit decides exactly as it does for Caelestia TV)."""
        self.jobs += 1
        n = "ctv-t%d-%d" % (self.jobs, int(time.time()))
        out = "/run/user/1000/%s.out" % n
        run = "%s %s %s >%s 2>&1; echo \"exit $?\" >>%s" % (env, HELPER, args, out, out)
        s, o = self.tv("systemd-run --user -q --collect --unit=%s -E TV_OS=1 -E WAYLAND_DISPLAY=$WAYLAND_DISPLAY bash -c %s"
                       % (n, _q(run)), 20)
        check(s == 0, "couldn't start `%s %s`" % (HELPER, args), o)
        return args, out

    def output(self, job):
        """(finished with status or None, JSON lines, raw text)"""
        s, o = self.sh("cat " + job[1], 10)
        if s != 0:
            return None, [], o
        lines, code = [], None
        for l in o.splitlines():
            m = re.fullmatch(r"exit (\d+)", l)
            if m:
                code = int(m.group(1))
                continue
            try:
                j = json.loads(l)
                if isinstance(j, dict):
                    lines.append(j)
            except ValueError:
                pass
        return code, lines, o

    def finish(self, job, ok=True, timeout=60, every=1.0, shots=False, watch=None):
        """Follow a helper command to its last line. ok: True, False (it has to refuse or
        fail, with a message)."""
        end, stage, o = time.time() + timeout, None, ""
        while time.time() < end:
            code, lines, o = self.output(job)
            steps = [l for l in lines if "stage" in l]
            if steps and steps[-1]["stage"] != stage:
                stage = steps[-1]["stage"]
                self.say("  %3d%% %s" % (100 * steps[-1].get("progress", 0), stage))
                if shots:
                    self.shot("%s-%s" % (shots, re.sub(r"\W+", "-", stage.lower()).strip("-")[:30]))
            if watch:
                watch(stage, lines)
            if code is not None:
                break
            time.sleep(every)
        else:
            raise AssertionError("`%s` didn't finish in %ss (last stage: %s)\n%s" % (job[0], timeout, stage, o[-2500:]))
        with open(os.path.join(self.out, self.name + "-helper.log"), "a") as f:
            f.write("$ %s %s\n%s\n\n" % (HELPER, job[0], o))
        last = lines[-1] if lines else {}
        check(last.get("done") is True, "`%s` ended without its {\"done\": true} line" % job[0], o)
        check(bool(last.get("ok")) == ok, "`%s` should have %s" % (job[0], "worked" if ok else "failed"), o)
        check((code == 0) == ok, "`%s` has ok=%s but exit status %s" % (job[0], last.get("ok"), code), o)
        check(ok or last.get("error"), "`%s` failed without a message" % job[0], o)
        return last

    def helper(self, args, ok=True, timeout=60, **k):
        r = self.finish(self.begin(args), ok, timeout, **k)
        self.say("%s -> %s" % (args, json.dumps(r)[:400]))
        return r

    # --- what the installed system looks like

    def version(self):
        return json.loads(self.root("cat " + RELEASE, 10))["version"]

    def cmdline(self):
        return self.sh("cat /proc/cmdline", 5)[1]

    def packages(self):
        return self.root("pacman -Q")

    def top(self):
        """Mount the whole btrfs disk and list its subvolumes."""
        return self.root("mkdir -p %s; mountpoint -q %s || mount -o subvolid=5 $(findmnt -no SOURCE / | sed 's/\\[.*//') %s\n"
                         "btrfs subvolume list %s | sed 's/.* path //'" % ((TOP,) * 4)).splitlines()

    def explain(self):
        """Everything useful for finding out why something didn't work."""
        print("\n----- %s: qemu %s" % (self.name, "running" if self.p.poll() is None else "stopped"))
        if self.p.poll() is None:
            try:
                self.shot("failed")
                s, o = self.sh("cat /proc/cmdline; findmnt -t btrfs,vfat,overlay; systemctl --failed --no-legend; "
                               "tr '\\n#' ' ' </efi/grub/grubenv | tr -s ' '; echo; "
                               "systemctl status greetd --no-pager -n 25; journalctl -b --no-pager -p warning | tail -40", 20)
                print(o if s is not None else "(Linux in the machine doesn't answer)")
            except Exception as e:
                print("(couldn't ask the machine: %s)" % e)
        for what, f, n in (("journal", self.journal, 60), ("serial", os.path.join(self.out, self.name + "-serial.log"), 25),
                           ("qemu", self.err.name, 10), ("helper", os.path.join(self.out, self.name + "-helper.log"), 20)):
            if os.path.exists(f) and os.path.getsize(f):
                print("----- %s, last lines of the %s\n%s" % (self.name, what, tail(f, n)))
        sys.stdout.flush()


class Repo:
    """out/update over HTTP, for the machine at http://10.0.2.2:PORT/, with faults to order."""

    def __init__(self, path):
        self.path = path
        self.fault = None            # called as fault(name) for packages; returns None|"corrupt"|"half"
        self.after = None            # called as after(name) once a file (or "not found") has been sent
        self.asked = []
        repo = self

        class H(http.server.BaseHTTPRequestHandler):
            def do_HEAD(self):
                self.do_GET(False)

            def do_GET(self, body=True):
                name = os.path.basename(self.path)
                f = os.path.join(repo.path, name)
                if not os.path.isfile(f):
                    repo.asked.append(name)
                    self.send_error(404)
                    if repo.after:
                        repo.after(name)
                    return
                with open(f, "rb") as fd:
                    data = fd.read()
                pkg = body and ".pkg.tar" in name and not name.endswith(".sig")
                repo.asked.append(name)
                fault = repo.fault(name) if pkg and repo.fault else None
                if fault == "corrupt":
                    m = len(data) // 2
                    data = data[:m] + bytes(b ^ 0x5A for b in data[m:m + 64]) + data[m + 64:]
                part = re.fullmatch(r"bytes=(\d+)-", self.headers.get("Range", ""))
                if part and 0 < int(part[1]) < len(data):    # goes on with a half download, as GitHub does
                    self.send_response(206)
                    self.send_header("Content-Range", "bytes %s-%d/%d" % (part[1], len(data) - 1, len(data)))
                    data = data[int(part[1]):]
                else:
                    self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                if not body:
                    return
                if fault == "half":
                    self.wfile.write(data[:len(data) // 2])
                    self.wfile.flush()
                    time.sleep(40)   # the cable is out: nothing more comes
                    return
                self.wfile.write(data)
                if repo.after:
                    self.wfile.flush()
                    repo.after(name)

            def log_message(self, *a):
                pass

        self.srv = http.server.ThreadingHTTPServer(("0.0.0.0", 0), H)
        self.srv.daemon_threads = True
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = "http://10.0.2.2:%d" % self.srv.server_port

    def packages(self):
        """How many times a package was asked for."""
        return len([n for n in self.asked if n.endswith(".pkg.tar.zst")])


class Test:
    def __init__(self, a):
        self.a = a
        self.tmp = tempfile.mkdtemp(prefix="ctv-disk-", dir=os.environ.get("RUNNER_TEMP"))
        self.disk = a.disk or os.path.join(self.tmp, "disk.qcow2")
        self.uefi = a.scenario == "install-uefi"
        self.vms = []
        self.live_only = ["/etc/caelestia-tv/live", "/etc/caelestia-tv/live-only", "/etc/mkinitcpio.conf.d/archiso.conf"]

    def vm(self, name, **k):
        v = TV("%s-%s" % (self.a.scenario, name), self.a.out, uefi=self.uefi, **k)
        self.vms.append(v)
        return v

    # --- installing

    def refusals(self, vm, disk, usb):
        """Everything `install run` has to say no to, without touching a disk."""
        dev = disk["path"]
        # Something on the disk that has to survive.
        vm.root("printf 'my old laptop' | dd of=%s bs=1M seek=3 conv=fsync status=none" % dev)
        sums = "for d in %s %s; do head -c 64M $d | sha256sum; done; lsblk -nro NAME,PARTUUID,FSTYPE,UUID" % (dev, usb)
        before = vm.root(sums)
        for args in ("install run " + dev, "install run %s --confirm" % dev, "install run %s --confirm /dev/other" % dev,
                     "install run /dev/nothere --confirm /dev/nothere", "install run --confirm " + dev,
                     "install run {0} --confirm {0}".format(usb), "install run /dev/null --confirm /dev/null",
                     "install run /etc/hostname --confirm /etc/hostname"):
            vm.helper(args, ok=False, timeout=30)
        after = vm.root(sums)
        check(before == after, "a refused install changed a disk", "before:\n%s\nafter:\n%s" % (before, after))
        vm.say("ok: refused installs changed nothing")

    def install(self, refuse=False):
        """The installed disk every scenario starts from. No network at all: it has to work offline."""
        if self.a.disk and os.path.exists(self.a.disk):
            print("using the installed disk", self.a.disk)
            return
        subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", self.disk, "500G"], check=True)
        vm = self.vm("live", iso=self.a.iso, disk=self.disk, net=False)
        time.sleep(8)
        vm.shot("boot")
        vm.agent(150)
        vm.ready(150)
        time.sleep(3)
        vm.shot("live")
        self.live_only = sorted(set(self.live_only) | set(vm.sh("cat /etc/caelestia-tv/live-only")[1].split()))
        info = vm.helper("info")
        check(info.get("live") is True and not info.get("installed"), "`info` doesn't know this is the live ISO", info)
        usb = vm.root("lsblk -dnro PATH,TRAN | awk '$2==\"usb\"{print $1}'", 10)
        check(usb.startswith("/dev/"), "the test machine has no USB stick", usb)
        disks = vm.helper("install disks").get("disks", [])
        mine = [d for d in disks if DISK_MODEL in (d.get("model") or "")]
        check(len(mine) == 1, "`install disks` should list the test disk once", disks)
        check(usb not in [d["path"] for d in disks], "`install disks` lists the USB stick it runs from (%s)" % usb, disks)
        check(not [d for d in disks if d.get("isBootMedium")], "`install disks` lists a boot medium", disks)
        check(len(disks) == 1, "`install disks` lists something that isn't a disk to install on", disks)
        check(480 <= mine[0]["sizeGB"] <= 540 and not mine[0]["removable"], "wrong size, or not a removable disk", mine)
        if refuse:
            self.refusals(vm, mine[0], usb)
        path = mine[0]["path"]
        t = time.time()
        r = vm.finish(vm.begin("install run {0} --confirm {0}".format(path)), timeout=420, shots="install")
        vm.say("installed in %ds" % (time.time() - t))
        check(r.get("needsRestart") is True, "`install run` should say needsRestart", r)
        left = vm.sh("findmnt -rno TARGET,SOURCE | grep %s" % path)[1]
        check(not left, "the installer left the new disk mounted", left)
        vm.off()

    def installed(self, vm):
        """Is this a complete, clean installed system?"""
        opts = vm.root("findmnt -rno TARGET,FSTYPE,OPTIONS -t btrfs,vfat")
        for target, sub in (("/", "@"), ("/home", "@home"), ("/var/log", "@var_log"), ("/var/cache/pacman/pkg", "@pkg")):
            check(re.search(r"^%s btrfs \S*subvol=/%s(,|$)" % (target, sub), opts, re.M), "%s isn't on subvolume %s" % (target, sub), opts)
        subs = vm.top()
        check(set(subs) == {"@", "@home", "@var_log", "@pkg"}, "the wrong subvolumes", subs)
        fstab = vm.root("cat /etc/fstab; findmnt --verify 2>&1")
        check(re.search(r"^\S+\s+/efi\s+vfat", fstab, re.M), "/efi isn't in fstab", fstab)
        check(re.search(r"^\S+\s+/home\s+btrfs\s+\S*subvol=/?@home", fstab, re.M), "/home isn't in fstab", fstab)
        check("0 parse errors, 0 errors" in fstab or "Success" in fstab, "fstab has errors", fstab)
        check(not re.search(r"^/dev/sd", fstab, re.M), "fstab should use UUIDs, disk names change", fstab)
        parts = vm.root("d=/dev/$(lsblk -no PKNAME $(findmnt -no SOURCE / | sed 's/\\[.*//')); lsblk -nro NAME,PARTTYPENAME,SIZE,FSTYPE $d; sfdisk --verify $d 2>&1")
        check(re.search("BIOS.x20boot|BIOS boot", parts) and re.search("EFI", parts), "missing the BIOS boot or EFI partition", parts)
        check("No errors detected" in parts, "the partition table has problems", parts)
        left = [f for f in self.live_only if vm.sh("test -e " + _q(f), 10)[0] == 0]
        preset = "/etc/mkinitcpio.d/linux-lts.preset"
        left = [f for f in left if f != preset]
        check(not left, "live-only files on the installed disk", left)
        vm.root("test -s %s && ! grep -q archiso %s" % (preset, preset))
        s, o = vm.sh("grep -ril archiso /etc/mkinitcpio* /etc/fstab /efi/grub/grub.cfg /etc/systemd/system 2>/dev/null; "
                     "grep -o archiso /proc/cmdline; ls -d /run/archiso 2>/dev/null; true")
        check(not o, "traces of the live ISO", o)
        vm.root("test -s /boot/vmlinuz-linux-lts && test -s /boot/initramfs-linux-lts.img && "
                "test -s /efi/EFI/BOOT/BOOTX64.EFI && test -s /efi/grub/i386-pc/core.img && test -s /efi/grub/grubenv")
        check(vm.root("id tv").startswith("uid=1000(tv)"), "the user isn't uid 1000", vm.root("id tv"))
        check(re.fullmatch("[0-9a-f]{32}", vm.root("cat /etc/machine-id")), "no machine-id", "")
        vm.root("cd / && test $(stat -c %U /home/tv) = tv && ! find /home/tv -not -user tv | grep .")
        # Give slow starters a moment, then nothing may have failed.
        state = vm.sh("timeout 60 systemctl is-system-running --wait; systemctl --failed --no-legend --plain; "
                      "runuser -u tv -- env XDG_RUNTIME_DIR=/run/user/1000 systemctl --user --failed --no-legend --plain", 80)[1]
        check(state.strip() == "running", "failed units", state)
        info = vm.helper("info")
        check(info.get("installed") is True and not info.get("live"), "`info` doesn't know it is installed", info)
        st = vm.helper("update status")
        check(not st.get("pending") and not st.get("rolledBack"), "a new install has an update pending", st)
        vm.say("ok: a clean installed system")

    def first_boot(self, name="disk", net=False):
        """Boot the disk alone."""
        vm = self.vm(name, disk=self.disk, net=net)
        for t in (4, 5):
            time.sleep(t)
            vm.shot("boot")
        vm.agent(150)
        vm.ready(150)
        time.sleep(3)
        vm.shot("tv")
        return vm

    def install_test(self):
        self.install(refuse=not self.uefi)
        vm = self.first_boot()
        self.installed(vm)
        if self.uefi:
            vm.root("test -d /sys/firmware/efi")
        vm.restart("second-boot")
        self.installed(vm)
        vm.say(vm.sh("free -m | head -2; systemd-analyze; df -h / | tail -1")[1])
        vm.off()
        errors = [e for v in self.vms for e in v.qml_errors()]
        check(not errors, "QML errors in the journal", "\n".join(errors[:20]))

    # --- updating

    def online(self):
        """An installed machine on the network, whose updates come from out/update."""
        check(self.a.update and os.path.exists(os.path.join(self.a.update, "release.json")), "needs --update out/update")
        with open(os.path.join(self.a.update, "release.json")) as f:
            self.next = json.load(f)
        self.install()
        self.repo = Repo(self.a.update)
        vm = self.first_boot("tv", net=True)
        self.old = vm.version()
        check(self.old != self.next["version"], "out/update has the version that's already installed", self.old)
        self.use_repo(vm)
        vm.root("runuser -u tv -- bash -c " + _q("mkdir -p ~tv/Videos ~tv/.config; echo 'still here' > %s" % _q(KEEP)))
        vm.until("the network", lambda: vm.sh("curl -sf -m 5 -o /dev/null %s/release.json" % self.repo.url, 10)[0] == 0, 60)
        return vm

    def use_repo(self, vm):
        """The updater's own override for tests, so the packages keep saying the real address."""
        vm.root("mkdir -p /etc/caelestia-tv; printf '[caelestia-tv]\\nSigLevel = Optional TrustAll\\nServer = %s\\n' "
                ">/etc/caelestia-tv/repo-override" % self.repo.url)

    def kept(self, vm):
        check(vm.root("cat " + _q(KEEP)) == "still here", "the file in /home changed")

    def check_update(self, vm):
        state = "pacman -Q; cat /var/lib/pacman/sync/*.db 2>/dev/null | sha256sum; btrfs subvolume list / | sed 's/.* path //'"
        before = vm.root(state)
        r = vm.helper("update check", timeout=240)    # the first one also makes the package keys
        check(r.get("available") is True, "`update check` didn't find the update", r)
        check(r.get("current") == self.old and r.get("latest") == self.next["version"], "wrong versions (%s, %s)" % (self.old, self.next), r)
        check(self.next["notes"] in (r.get("notes") or ""), "`update check` doesn't have the notes", r)
        check(vm.root(state) == before, "checking for updates changed the system")
        check(not vm.helper("update status").get("pending"), "checking for updates made one pending")
        vm.say("ok: found the update, changed nothing")

    def apply(self, vm, **k):
        """The update is made in a copy, which becomes @; the running system stays as it was."""
        packages = vm.packages()
        r = vm.finish(vm.begin("update apply"), timeout=400, shots="update", **k)
        self.applied(vm, r, packages)

    def applied(self, vm, r, packages):
        check(r.get("needsRestart") is True, "`update apply` should say needsRestart", r)
        subs = vm.top()
        check("@rollback" in subs and "@" in subs and "@next" not in subs, "the wrong subvolumes after `update apply`", subs)
        for sub, want in (("@", self.next["version"]), ("@rollback", self.old)):
            v = json.loads(vm.root("cat %s/%s%s" % (TOP, sub, RELEASE)))["version"]
            check(v == want, "%s should have version %s" % (sub, want), v)
        check(vm.packages() == packages and vm.version() == self.old, "`update apply` changed the running system")
        check(vm.helper("update status").get("pending") is True, "not pending after `update apply`")
        check(vm.ipc("ping")[1] == "pong", "Caelestia TV stopped while updating")
        self.kept(vm)

    def healthy(self, vm):
        vm.until("boot-ok marked this boot healthy", lambda: vm.helper("update status").get("pending") is False, 100, 4)

    def update(self, arch=False):
        vm = self.online()
        before = set(vm.root("pacman -Q").splitlines())
        self.check_update(vm)
        self.apply(vm)
        r = vm.helper("update check", timeout=120)
        check(r.get("available") is False, "offers the update again before the restart", r)
        # Settings changed between the update and the restart have to come along.
        vm.helper("hostname set 'Living Room'")
        vm.restart("updated")
        check(vm.version() == self.next["version"], "the new version isn't running", vm.version())
        new = sorted(x for x in set(vm.root("pacman -Q").splitlines()) - before if not x.startswith("caelestia-tv-"))
        vm.say("Arch packages changed: %d: %s" % (len(new), ", ".join(new)))
        check(bool(new) == arch, "this update should%s change Arch's packages" % ("" if arch else "n't"), new)
        name = vm.helper("info").get("hostname")
        check(name == "Living Room", "the name set after `update apply` was lost", name)
        check("ctv.rolledback" not in vm.cmdline(), "rolled back instead of starting the update")
        self.healthy(vm)
        vm.shot("healthy")
        st = vm.helper("update status")
        check(not st.get("rolledBack"), "a good update says it was rolled back", st)
        self.kept(vm)
        state = vm.sh("systemctl --failed --no-legend --plain")[1]
        check(not state, "failed units after the update", state)
        # And it stays: one more start, which mustn't count towards a rollback.
        vm.restart("next-boot")
        check(vm.version() == self.next["version"] and not vm.helper("update status").get("pending"), "the update didn't stay")
        r = vm.helper("update check", timeout=120)
        check(r.get("available") is False, "still offers an update that is installed", r)
        vm.off()

    def update_arch(self):
        """An update that also moves to another day of Arch: real system packages."""
        self.update(arch=True)

    def rollback(self, sabotage, patience, starts):
        """The update never gets healthy: the old version has to come back by itself.
        sabotage is run in the updated system's folder; `starts` is how many times the
        computer should restart by itself until the old version is back for good."""
        vm = self.online()
        self.apply(vm)
        vm.root("cd %s/@ && { %s\n}\nsync" % (TOP, sabotage))
        vm.say("sabotaged:", sabotage)
        vm.root("runuser -u tv -- touch /home/tv/after-update")
        old, resets = vm.boot_id(), vm.resets
        vm.power("reboot")
        # A machine that hangs is switched off and on again, as its owner would. Seen from
        # here it is only a black screen, so that happens after `patience` seconds.
        pressed, seen, since, end = 0, set(), time.time(), time.time() + 600
        while True:
            check(vm.p.poll() is None, "the machine stopped")
            check(time.time() < end, "no way back: 10 minutes after the bad update the old version still isn't running")
            vm.q("query-status")
            s, o = vm.sh("cat /proc/sys/kernel/random/boot_id /proc/cmdline; cat " + RELEASE, 5)
            if s == 0 and not o.startswith(str(old)):
                bid, cmd, rel = o.split("\n", 2)
                if bid not in seen:
                    seen.add(bid)
                    vm.say("start %d: version %s, %s" % (len(seen), json.loads(rel)["version"], cmd))
                    vm.say("grubenv:", vm.sh("tr '\\n#' ' ' </efi/grub/grubenv | tr -s ' '", 10)[1])
                if json.loads(rel)["version"] == self.old and "ctv.rolledback" not in cmd and vm.ipc("ping")[1] == "pong":
                    break
            if time.time() - max(since, vm.reset_at) > patience:
                pressed += 1
                vm.say("nothing for %d seconds: off and on again" % patience)
                vm.shot("bad-start-%d" % pressed)
                check(pressed <= 5, "switched off and on %d times and it still doesn't work" % (pressed - 1))
                vm.pull_the_plug()
                since = time.time()
            time.sleep(2)
        vm.q("query-status")
        resets = vm.resets - resets
        vm.say("ok: the old version is back (%d starts, Linux seen in %d of them, power button used %d times)" % (resets, len(seen), pressed))
        time.sleep(4)
        vm.shot("rolled-back")
        check(not pressed, "it didn't come back by itself: somebody had to switch it off and on %d times" % pressed)
        check(resets == starts, "it took %d starts until the old version was back, not %d" % (resets, starts))
        self.kept(vm)
        vm.root("test -e /home/tv/after-update")
        subs = vm.top()
        check([s for s in subs if s.startswith("@broken")], "the bad version wasn't kept as @broken-<date>", subs)
        opts = vm.root("findmnt -no OPTIONS /")
        check(re.search(r"subvol=/@(,|$)", opts), "not running from @", opts)
        st = vm.helper("update status")
        check(st.get("rolledBack") is True and not st.get("pending"), "`update status` should say rolledBack", st)
        check(st.get("from") == self.old and st.get("to") == self.next["version"] or
              st.get("to") == self.old and st.get("from") == self.next["version"], "`update status` has the wrong versions", st)
        vm.helper("update ack")
        check(not vm.helper("update status").get("rolledBack"), "`update ack` didn't clear the notice")
        # The old version has to be a normal system again, not one start away from trouble.
        vm.restart("after-rollback")
        check(vm.version() == self.old, "wrong version after one more restart", vm.version())
        st = vm.helper("update status")
        check(not st.get("rolledBack") and not st.get("pending"), "the notice came back", st)
        vm.off()

    # Restarts: into the update (twice, both bad), into @rollback, and into it as @ again.
    def rollback_session(self):
        """Linux starts, but nothing gets on the screen. The watchdog's limit is shortened."""
        self.rollback("mv usr/bin/kwin_wayland usr/bin/kwin_wayland.gone; mkdir -p etc/caelestia-tv; echo 75 >etc/caelestia-tv/watchdog-seconds", 200, 4)

    def rollback_boot(self):
        """The start image is damaged: the kernel panics."""
        self.rollback("truncate -s 1M boot/initramfs-linux-lts.img", 60, 4)

    def rollback_kernel(self):
        """The kernel itself is damaged: GRUB can't start it, and takes the old one at once."""
        self.rollback("dd if=/dev/zero of=boot/vmlinuz-linux-lts bs=4k count=16 conv=notrunc,fsync status=none", 90, 2)

    def failed_update(self):
        vm = self.online()
        self.check_update(vm)
        packages = vm.packages()
        state = "cat %s; sha256sum /boot/*; systemctl is-active greetd; tr -d '#' </efi/grub/grubenv" % RELEASE
        before = vm.root(state)
        cut, stages = threading.Event(), set()

        def pull(stage, lines):
            stages.update(l["stage"] for l in lines if "stage" in l)
            if cut.is_set() and not self.unplugged:
                self.unplugged = True
                vm.cable(False)

        def plug():
            if self.unplugged:
                vm.cable(True)
            self.unplugged = False
            cut.clear()
            stages.clear()
            self.repo.fault = self.repo.after = None
            self.repo.asked.clear()

        self.unplugged = False
        # `update apply` gets the small release package first, to look inside. The faults are for
        # the second time, the real download, when the copy of the system is already there.
        real = lambda: self.repo.packages() >= 2
        for what, fault in (("a damaged package", lambda name: "corrupt" if real() else None),
                            ("the network cut during the download", lambda name: (cut.set() or "half") if real() else None)):
            vm.say("=== an update with", what)
            plug()
            self.repo.fault = fault
            vm.finish(vm.begin("update apply"), ok=False, timeout=240, every=0.2, watch=pull)
            check(real() and "Making a copy of the system" in stages and "Installing the update" not in stages,
                  "it failed, but not during the real download", "%s\n%s" % (stages, self.repo.asked))
            check(vm.packages() == packages, "a failed update changed the packages")
            now = vm.root(state)
            check(now == before, "a failed update changed the system", "before:\n%s\nafter:\n%s" % (before, now))
            subs = vm.top()
            check(set(subs) == {"@", "@home", "@var_log", "@pkg"}, "a failed update left something behind", subs)
            check(not vm.helper("update status").get("pending"), "a failed update is pending")
            check(vm.ipc("ping")[1] == "pong", "Caelestia TV stopped")
            vm.shot("after-failure")
        plug()
        vm.restart("still-boots")
        check(vm.version() == self.old, "wrong version after a failed update", vm.version())
        check(not vm.helper("update status").get("rolledBack"), "says it rolled back")
        vm.until("the network", lambda: vm.sh("curl -sf -m 5 -o /dev/null %s/release.json" % self.repo.url, 10)[0] == 0, 60)
        # Nothing was left behind (a lock, a damaged download) that stops the next one, and
        # once everything is downloaded it doesn't need the network any more.
        vm.say("=== an update with the network cut after the download")
        self.repo.after = lambda name: cut.set() if real() and name.endswith(".sig") else None
        self.apply(vm, every=0.2, watch=pull)
        check(self.unplugged, "the network was never cut", self.repo.asked)
        plug()
        vm.restart("good-update")
        check(vm.version() == self.next["version"], "the good update isn't running")
        self.healthy(vm)
        vm.off()

    def power_cut(self):
        """The plug is pulled while packages are being installed, and right after an update."""
        vm = self.online()
        job = vm.begin("update apply")
        vm.until("packages are being installed", lambda: vm.sh(
            "grep -q '\\[ALPM\\] upgraded caelestia-tv-release' /var/log/pacman.log && echo yes", 5)[1] == "yes", 300, 0.1)
        old = vm.boot_id()
        vm.pull_the_plug()
        vm.say(job[0], "was cut off")
        vm.new_boot(old)
        vm.ready(150)
        vm.shot("after-power-cut")
        self.kept(vm)
        check(vm.version() == self.old, "not the version from before", vm.version())
        check("ctv." not in vm.cmdline(), "a half-made update was started", vm.cmdline())
        self.healthy(vm)
        check(not vm.helper("update status").get("rolledBack"), "says it rolled back")
        check(vm.sh("pacman -Dk")[0] == 0, "the package database is damaged", vm.sh("pacman -Dk")[1])
        # Updating has to work from here, also when it's the plug that restarts the TV.
        self.apply(vm)
        old = vm.boot_id()
        vm.pull_the_plug()
        vm.new_boot(old)
        vm.ready(150)
        vm.shot("updated")
        check(vm.version() == self.next["version"], "the update isn't running", vm.version())
        self.healthy(vm)
        self.kept(vm)
        vm.off()


SCENARIOS = {
    "install-bios": Test.install_test, "install-uefi": Test.install_test, "update": Test.update, "update-arch": Test.update_arch,
    "rollback-session": Test.rollback_session, "rollback-boot": Test.rollback_boot,
    "rollback-kernel": Test.rollback_kernel, "failed-update": Test.failed_update, "power-cut": Test.power_cut,
}


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("scenario", choices=SCENARIOS)
    p.add_argument("iso")
    p.add_argument("out")
    p.add_argument("--update", help="the folder with the next version's packages (out/update)")
    p.add_argument("--disk", help="keep the installed disk here, and use it when it's already there")
    a = p.parse_args()
    os.makedirs(a.out, exist_ok=True)

    def late(*_):
        raise AssertionError("the whole test took more than %d minutes" % (BUDGET // 60))
    signal.signal(signal.SIGALRM, late)
    signal.alarm(BUDGET)
    t = Test(a)
    start, failed = time.time(), None
    try:
        SCENARIOS[a.scenario](t)
    except (Exception, KeyboardInterrupt) as e:
        signal.alarm(120)
        traceback.print_exc()
        failed = str(e) or type(e).__name__
        if t.vms:
            t.vms[-1].explain()
    finally:
        signal.alarm(60)
        for v in t.vms:
            try:
                v.stop()
            except Exception:
                v.p.kill()
        shutil.rmtree(t.tmp, ignore_errors=True)
    print("\n%s: %s in %ds" % ("FAILED" if failed else "PASSED", a.scenario, time.time() - start))
    if failed:
        print("FAILED:", failed)
    sys.exit(bool(failed))


if __name__ == "__main__":
    main()
