"""A QEMU machine to test Caelestia TV OS in, without changing the ISO at all.

systemd takes extra units from the machine it runs on (credentials in SMBIOS), so the test
adds a small root helper on a virtio serial port that way: the ISO and the installed disk
are exactly what a real TV gets.
"""
import base64
import json
import os
import re
import socket
import subprocess
import time

AGENT = r'''
import base64,subprocess,os,threading
def log():
    f=open("/dev/virtio-ports/ctvlog","wb",0)
    subprocess.run(["journalctl","-b","-f","-n","all","-o","short-monotonic","--no-hostname"],stdout=f)
threading.Thread(target=log,daemon=True).start()
p=open("/dev/virtio-ports/ctv","r+b",0)
b=b""
while True:
    c=p.read(4096)
    if not c:
        import time;time.sleep(.2);continue
    b+=c
    while b"\n" in b:
        l,b=b.split(b"\n",1)
        if not l.strip():continue
        i,s=l.split(b" ",1)
        try:
            r=subprocess.run(["bash","-c",base64.b64decode(s).decode()],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=900)
            o,c2=r.stdout,r.returncode
        except Exception as e:
            o,c2=str(e).encode(),99
        p.write(i+b" %d "%c2+base64.b64encode(o)+b"\n")
'''
UNIT = """[Unit]
DefaultDependencies=no
StartLimitIntervalSec=0
# An installed system also has systemd in its start image, where there's no Python.
ConditionPathExists=!/etc/initrd-release
After=dev-virtio\\x2dports-ctv.device systemd-journald.service local-fs.target
[Service]
ExecStart=/usr/bin/python3 -c "import base64;exec(base64.b64decode('%s'))"
Restart=always
RestartSec=1
""" % base64.b64encode(AGENT.encode()).decode()
DROPIN = "[Unit]\nWants=ctv-test.service\n"

BAD_QML = re.compile(r"TypeError|ReferenceError|is not a type|module \"[^\"]+\" is not installed|Failed to load configuration|"
                     r"Cannot assign|Type \S+ unavailable|is not a function")


def cred(name, text):
    return ["-smbios", "type=11,value=io.systemd.credential.binary:%s=%s" % (name, base64.b64encode(text.encode()).decode())]


class VM:
    def __init__(self, name, out, iso=None, disk=None, uefi=False, res=(1366, 768), net=True):
        self.name, self.out, self.res = name, out, res
        os.makedirs(out, exist_ok=True)
        self.dir = os.path.abspath(os.path.join(out, "." + name))
        os.makedirs(self.dir, exist_ok=True)
        for f in os.listdir(self.dir):
            if f.endswith(".sock"):
                os.unlink(os.path.join(self.dir, f))
        self.n = 0
        self.shots = 0
        s = lambda x: os.path.join(self.dir, x)
        self.journal = os.path.join(out, name + "-journal.log")
        cmd = ["qemu-system-x86_64", "-machine", "q35,accel=kvm:tcg", "-cpu", "IvyBridge" if os.access("/dev/kvm", os.W_OK) else "max",
               "-m", "4096", "-smp", "2", "-display", "none", "-nodefaults",
               "-device", "virtio-vga,xres=%d,yres=%d" % res,
               "-device", "virtio-keyboard-pci", "-device", "qemu-xhci",
               "-audiodev", "none,id=a", "-device", "intel-hda", "-device", "hda-duplex,audiodev=a",
               "-device", "virtio-serial-pci",
               "-chardev", "socket,id=c,path=%s,server=on,wait=off" % s("ctl.sock"),
               "-device", "virtserialport,chardev=c,name=ctv",
               "-chardev", "file,id=l,path=%s" % self.journal, "-device", "virtserialport,chardev=l,name=ctvlog",
               "-chardev", "file,id=s,path=%s" % os.path.join(out, name + "-serial.log"), "-serial", "chardev:s",
               "-qmp", "unix:%s,server=on,wait=off" % s("qmp.sock")]
        cmd += cred("systemd.extra-unit.ctv-test.service", UNIT) + cred("systemd.unit-dropin.basic.target", DROPIN)
        cmd += ["-netdev", "user,id=n", "-device", "e1000e,netdev=n"] if net else []
        if uefi:
            code = "/usr/share/OVMF/OVMF_CODE_4M.fd"
            var = s("vars.fd")
            if not os.path.exists(var):
                subprocess.run(["cp", "/usr/share/OVMF/OVMF_VARS_4M.fd", var], check=True)
            cmd += ["-drive", "if=pflash,format=raw,readonly=on,file=" + code, "-drive", "if=pflash,format=raw,file=" + var]
        if disk:
            cmd += ["-drive", "if=none,id=d,format=qcow2,cache=unsafe,discard=unmap,file=" + disk,
                    "-device", "ahci,id=ahci", "-device", "ide-hd,drive=d,bus=ahci.0,model=TV-TEST-DISK,bootindex=%d" % (2 if iso else 1)]
        if iso:
            # As a USB stick, the way it's really used.
            cmd += ["-drive", "if=none,id=u,format=raw,readonly=on,file=" + iso, "-device", "usb-storage,drive=u,removable=on,bootindex=1"]
        self.err = open(os.path.join(out, name + "-qemu.log"), "w")
        self.start = time.time()
        self.p = subprocess.Popen(cmd, stdout=self.err, stderr=self.err)
        self.qmp = self._sock("qmp.sock")
        self.qf = self.qmp.makefile("rwb", 0)
        self.qf.readline()
        self.q("qmp_capabilities")
        self.ctl = self._sock("ctl.sock")
        self.buf = b""

    def _sock(self, f):
        for _ in range(100):
            try:
                s = socket.socket(socket.AF_UNIX)
                s.connect(os.path.join(self.dir, f))
                return s
            except OSError:
                if self.p.poll() is not None:
                    raise RuntimeError("qemu stopped: " + open(self.err.name).read())
                time.sleep(0.1)
        raise RuntimeError("no " + f)

    def say(self, *a):
        print("[%s %5.1fs]" % (self.name, time.time() - self.start), *a, flush=True)

    def q(self, cmd, **args):
        self.qf.write(json.dumps({"execute": cmd, "arguments": args}).encode() + b"\n")
        while True:
            r = json.loads(self.qf.readline())
            if "return" in r or "error" in r:
                return r

    def shot(self, label):
        self.shots += 1
        f = os.path.abspath(os.path.join(self.out, "%s-%02d-%s.png" % (self.name, self.shots, label)))
        self.q("screendump", filename=f, format="png")
        self.say("screenshot", os.path.basename(f))
        return f

    def key(self, *keys, wait=0.35):
        for k in keys:
            self.q("send-key", keys=[{"type": "qcode", "data": x} for x in k.split("+")])
            time.sleep(wait)

    def sh(self, script, timeout=60):
        """Run a script as root in the machine: (status, output)."""
        self.n += 1
        tag = b"%d-%d" % (self.n, int(time.time()))
        line = tag + b" " + base64.b64encode(script.encode()) + b"\n"
        self.ctl.sendall(line)
        end = time.time() + timeout
        while time.time() < end:
            self.ctl.settimeout(1)
            try:
                self.buf += self.ctl.recv(65536)
            except TimeoutError:
                continue
            while b"\n" in self.buf:
                l, self.buf = self.buf.split(b"\n", 1)
                p = l.split(b" ")
                if p[0] == tag:
                    return int(p[1]), base64.b64decode(p[2]).decode(errors="replace").strip()
        return None, "no answer in %ss" % timeout

    def tv(self, cmd, timeout=60):
        """Run a command as the TV user, inside the session."""
        return self.sh("runuser -u tv -- env HOME=/home/tv TV_OS=1 XDG_RUNTIME_DIR=/run/user/1000 "
                       "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus "
                       "WAYLAND_DISPLAY=$(cd /run/user/1000 && ls -d wayland-? | head -1) bash -c " + _q(cmd), timeout)

    def ipc(self, *args):
        a = " ".join(_q(x) for x in args)
        return self.tv("$(command -v quickshell || command -v qs) ipc -p $XDG_RUNTIME_DIR/caelestia-tv-mode/root/shell.qml call tv " + a, 15)

    def where(self):
        return self.ipc("where")[1]

    def until(self, what, test, timeout=60, every=1.0):
        end = time.time() + timeout
        last = None
        while time.time() < end:
            if self.p.poll() is not None:
                raise AssertionError("the machine stopped while waiting for " + what)
            last = test()
            if last:
                self.say("ok:", what)
                return last
            time.sleep(every)
        raise AssertionError("waited %ss for: %s" % (timeout, what))

    def agent(self, timeout=180):
        self.until("Linux is up", lambda: self.sh("echo hi", 5)[1] == "hi", timeout)

    def ready(self, timeout=180):
        self.until("Caelestia TV is running", lambda: self.ipc("ping")[1] == "pong", timeout, 2)

    def qml_errors(self):
        lines = open(self.journal, errors="replace").read().splitlines() if os.path.exists(self.journal) else []
        return sorted({re.sub(r"^\[[^\]]*\]\s*", "", l) for l in lines if BAD_QML.search(l)})

    def wait_exit(self, timeout=90):
        self.p.wait(timeout)

    def stop(self):
        if self.p.poll() is None:
            self.sh("journalctl --flush; sync", 10)
            time.sleep(0.5)
            try:
                self.q("quit")
                self.p.wait(10)
            except Exception:
                self.p.kill()


def _q(s):
    return "'" + s.replace("'", "'\\''") + "'"
