"""Fast checks without a TV, root or network: python3 -m unittest discover -s tests"""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

FILES = pathlib.Path(__file__).resolve().parent.parent / "files"
sys.dont_write_bytecode = True
sys.path.insert(0, str(FILES))

from ctv import common, grub, health, install, parse, rootcmds, sysroot, update  # noqa: E402


def load_cli():
    loader = importlib.machinery.SourceFileLoader("cli", str(FILES / "caelestia-tv-system"))
    spec = importlib.util.spec_from_loader("cli", loader)
    m = importlib.util.module_from_spec(spec)
    loader.exec_module(m)
    return m


cli = load_cli()


def lines(fn, *a):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = fn(*a)
    return code, [json.loads(x) for x in out.getvalue().splitlines()]


class Arguments(unittest.TestCase):
    def bad(self, kind, *values):
        for v in values:
            with self.subTest(kind=kind, value=v), self.assertRaises(common.Fail):
                common.arg(kind, v)

    def test_good(self):
        for kind, v in [("mac", "AA:bb:00:11:22:33"), ("zone", "America/Argentina/Buenos_Aires"), ("zone", "UTC"),
                        ("lang", "ar_EG"), ("lang", "en_US.UTF-8"), ("layout", "us,ara"), ("mode", "1920x1080@59.94"),
                        ("disk", "/dev/sda"), ("disk", "/dev/nvme0n1"), ("disk", "/dev/mmcblk0"), ("disk", "/dev/vda"),
                        ("sound", "alsa_card.pci-0000_00_1b.0|output:hdmi-stereo"), ("power", "off")]:
            self.assertEqual(common.arg(kind, v), v)

    def test_bad(self):
        self.bad("disk", "/dev/sda1", "/dev/nvme0n1p1", "sda", "/dev/../etc/passwd", "/dev/sda\n", "/dev/loop0",
                 "/dev/mapper/x", "", "-a", None)
        self.bad("zone", "../../etc/shadow", "/etc/passwd", "Europe/../x", "a b", "A/B/C/D", "")
        self.bad("mac", "AA:BB", "AA:BB:CC:DD:EE:FF;x", "aa-bb-cc-dd-ee-ff")
        self.bad("lang", "en", "en_US.UTF-8\nLD_PRELOAD=x", "../x", "C")
        self.bad("layout", "us;rm", "../us", "us,", "US")
        self.bad("mode", "1920x1080", "x@60", "1920x1080@60; reboot")
        self.bad("output", "--help", "a.b", "")
        self.bad("power", "halt", "reboot ")

    def test_names(self):
        self.assertEqual(common.hostname_from("Living Room TV!"), "living-room-tv")
        self.assertEqual(common.hostname_from("تلفاز"), "caelestia-tv")
        self.assertEqual(common.device_name("  My \t TV "), "My TV")
        for v in ("", "a" * 61, "x\x00y", "a\x1bb"):
            with self.assertRaises(common.Fail):
                common.device_name(v)
        for v in ("", "a" * 33, "a\0b"):
            with self.assertRaises(common.Fail):
                common.ssid(v)
        self.assertEqual(common.password_line("secret pass\nrest"), "secret pass")
        with self.assertRaises(common.Fail):
            common.password_line("a\x07b")

    def test_live_only_paths(self):
        self.assertEqual(install.live_only("# c\n/etc/a\n\n/usr/lib/b/c\n"), ["/etc/a", "/usr/lib/b/c"])
        for v in ("/etc", "/", "etc/a", "/etc/../usr", "/etc//a", "/etc/a/"):
            with self.subTest(v), self.assertRaises(common.Fail):
                install.live_only(v)


class Protocol(unittest.TestCase):
    def test_unknown(self):
        for argv in ([], ["nope"], ["wifi"], ["wifi", "connect"], ["info", "x"], ["install", "run", "/dev/sda"]):
            code, out = lines(cli.main, argv)
            self.assertEqual((code, out), (1, [{"done": True, "ok": False, "error": "unknown command"}]), argv)
            code, out = lines(rootcmds.main, argv)
            self.assertEqual((code, out[-1]["error"]), (1, "unknown command"))

    def test_words(self):
        with mock.patch.object(cli, "root") as r:
            for argv, want in [(["power", "off"], ("power", "off")), (["wifi", "enable", "on"], ("wifi-enable", "on")),
                               (["time", "set-zone", "Africa/Cairo"], ("time-zone", "Africa/Cairo")),
                               (["install", "run", "/dev/sda", "--confirm", "/dev/sda"],
                                ("install-run", "/dev/sda", "/dev/sda")), (["hostname", "set", "TV 1"], ("hostname", "TV 1")),
                               (["update", "apply"], ("update-apply",)), (["setup", "done"], ("setup-done",))]:
                fn, args = cli.find(argv)
                fn(*args)
                r.assert_called_with(*want)

    def test_every_root_command_exists(self):
        import importlib
        for name, (fn, *kinds) in rootcmds.COMMANDS.items():
            if isinstance(fn, str):
                module, _, attr = fn.partition(":")
                fn = getattr(importlib.import_module("ctv." + module), attr)
            self.assertTrue(callable(fn), name)
            for k in kinds:
                self.assertTrue(callable(k) or k in common.PATTERNS)

    def test_errors_are_plain(self):
        with mock.patch.dict(rootcmds.COMMANDS, {"x": (lambda: 1 / 0,)}):
            code, out = lines(rootcmds.main, ["x"])
        self.assertEqual((code, out), (1, [{"done": True, "ok": False, "error": "Something went wrong"}]))

    def test_progress(self):
        _, out = lines(common.progress, 1.7, "Working")
        self.assertEqual(out, [{"progress": 1.0, "stage": "Working"}])

    def test_install_needs_live_and_confirmation(self):
        with mock.patch.object(install, "is_live", return_value=False):
            self.assertFalse(lines(rootcmds.main, ["install-run", "/dev/sda", "/dev/sda"])[1][-1]["ok"])
        with mock.patch.object(install, "is_live", return_value=True):
            self.assertEqual(lines(rootcmds.main, ["install-run", "/dev/sda", "/dev/sdb"])[1][-1]["error"],
                             "The disk wasn't confirmed")

    def test_update_on_live(self):
        with mock.patch.object(update, "is_live", return_value=True):
            self.assertFalse(lines(rootcmds.main, ["update-check"])[1][-1]["available"])
            self.assertFalse(lines(rootcmds.main, ["update-apply"])[1][-1]["ok"])


class AdminPassword(unittest.TestCase):
    # "secret" and nothing else (SHA-512, a cost every crypt library knows).
    HASH = "$6$rounds=1000$caelestia$EkZQVCYm9UOWzUqQZuxraOkSy.ZHBSRIbow0OE9Xy0KDrlYxkexI4VR5DQgjR5AOLgtWVn4Mk./uwBRmpsMCM1"

    def go(self, fn, stdin, shadow):
        self.ran = []
        with mock.patch.object(rootcmds, "read", lambda p, d="": f"root:!*:1::\ntv:{shadow}:1::\n"), \
                mock.patch.object(rootcmds, "run", lambda a, **k: self.ran.append((a[0], k.get("input")))), \
                mock.patch.object(rootcmds, "write_file", lambda p, *a: self.ran.append(p)), \
                mock.patch.object(rootcmds, "remove", lambda p: self.ran.append(("rm", p))), \
                mock.patch.object(rootcmds, "RUN_DIR", tempfile.gettempdir()), \
                mock.patch.object(rootcmds.time, "sleep"), mock.patch.object(sys, "stdin", io.StringIO(stdin)):
            return lines(rootcmds.main, [fn])[1][-1]

    def test_first_time(self):
        for none in ("!*", "", "x", "*", "!" + self.HASH):
            self.assertTrue(self.go("password-set", "new pass\n", none)["ok"])
            self.assertIn(("chpasswd", "tv:new pass\n"), self.ran)
        self.assertFalse(self.go("password-set", "abc\n", "!*")["ok"])
        self.assertFalse(self.go("password-set", "", "!*")["ok"])

    def test_change_needs_the_current_one(self):
        for stdin in ("new pass\n", "wrong\nnew pass\n", "\nnew pass\n", "a\nb\nc\n", self.HASH + "\nnew pass\n"):
            self.assertFalse(self.go("password-set", stdin, self.HASH)["ok"], stdin)
            self.assertEqual(self.ran, [])
        self.assertTrue(self.go("password-set", "secret\nnew pass\n", self.HASH)["ok"])
        self.assertIn(("chpasswd", "tv:new pass\n"), self.ran)

    def test_clear_needs_it_too(self):
        for stdin in ("", "wrong\n", "secret\nsecret\n"):
            self.assertFalse(self.go("password-clear", stdin, self.HASH)["ok"])
            self.assertEqual(self.ran, [])
        self.assertTrue(self.go("password-clear", "secret\n", self.HASH)["ok"])

    def test_unreadable_account_is_a_no(self):
        with mock.patch.object(rootcmds, "read", return_value=""), self.assertRaises(common.Fail):
            rootcmds.require_current("secret")


class Network(unittest.TestCase):
    LIST = "*:70:WPA2:Home\\: net\n :90:WPA2 WPA3:Home\\: net\n :40::Cafe\n :30:WPA3:Three\n :10:WPA2:\n"

    def test_list(self):
        self.assertEqual(parse.wifi_list(self.LIST, {"Cafe"}), [
            {"ssid": "Home: net", "signal": 90, "secure": True, "connected": True, "saved": False},
            {"ssid": "Cafe", "signal": 40, "secure": False, "connected": False, "saved": True},
            {"ssid": "Three", "signal": 30, "secure": True, "connected": False, "saved": False}])

    def test_security(self):
        self.assertEqual(parse.wifi_security(self.LIST, "Home: net"), "WPA2 WPA3")
        self.assertEqual(parse.wifi_security(self.LIST, "Cafe"), "")
        self.assertIsNone(parse.wifi_security(self.LIST, "Other"))

    def test_keyfile(self):
        k = rootcmds.wifi_keyfile("Hé[x]\n", "  pass\\word", "WPA2", False)
        self.assertIn("ssid=72;195;169;91;120;93;10;\n", k)
        self.assertIn("psk=\\s\\spass\\\\word\n", k)
        self.assertIn("key-mgmt=wpa-psk", k)
        self.assertIn("id=H_[x]_\n", k)
        self.assertIn("key-mgmt=sae", rootcmds.wifi_keyfile("a", "short", "WPA3", False))
        self.assertNotIn("security", rootcmds.wifi_keyfile("a", "", "", False))
        with self.assertRaises(common.Fail):
            rootcmds.wifi_keyfile("a", "short", "WPA2", False)
        with self.assertRaises(common.Fail):
            rootcmds.wifi_keyfile("a", "x" * 10, "WPA2 802.1X", False)


class Devices(unittest.TestCase):
    INFO = ("Device AA:BB:CC:DD:EE:FF (public)\n\tName: Xbox Wireless Controller\n\tAlias: Xbox Wireless Controller\n"
            "\tIcon: input-gaming\n\tPaired: yes\n\tTrusted: no\n\tConnected: no\n")

    def test_bluetooth(self):
        self.assertEqual(parse.bt_info(self.INFO), {"mac": "AA:BB:CC:DD:EE:FF", "name": "Xbox Wireless Controller",
                                                    "kind": "controller", "paired": True, "connected": False})
        self.assertIsNone(parse.bt_info("Device AA:BB:CC:DD:EE:FF not available"[:6]))
        self.assertEqual(parse.bt_kind("Fire TV Remote", "input-keyboard"), "remote")
        self.assertEqual(parse.bt_kind("WH-1000", "audio-headset"), "audio")
        self.assertEqual(parse.bt_devices("\x1b[0;92m[NEW]\x1b[0m Device AA:BB:CC:DD:EE:FF x\n[CHG] Device AA:BB:CC:DD:EE:FF RSSI"),
                         ["AA:BB:CC:DD:EE:FF"])
        self.assertFalse(parse.bt_has_name({"name": "AA-BB-CC-DD-EE-FF", "mac": "AA:BB:CC:DD:EE:FF"}))
        self.assertEqual(parse.bt_state("No default controller available\n"), {"available": False, "enabled": False})
        self.assertEqual(parse.bt_state("Controller AA:BB:CC:DD:EE:FF (public)\n\tPowered: yes\n"),
                         {"available": True, "enabled": True})

    def test_display(self):
        j = json.dumps({"outputs": [{"name": "HDMI-A-1", "connected": True, "currentModeId": "2", "scale": 1, "modes": [
            {"id": "1", "refreshRate": 60, "size": {"width": 1280, "height": 720}},
            {"id": "2", "refreshRate": 59.9402, "size": {"width": 1920, "height": 1080}},
            {"id": "3", "refreshRate": 24, "size": {"width": 1920, "height": 1080}}]}]})
        o = parse.displays("some warning\n" + j)[0]
        self.assertEqual(o["current"], {"w": 1920, "h": 1080, "hz": 59.94})
        self.assertEqual([m["id"] for m in o["modes"]], ["2", "3", "1"])
        self.assertEqual(parse.pick_mode(o["modes"], "1920x1080@60"), "2")
        self.assertEqual(parse.pick_mode(o["modes"], "1920x1080@24"), "3")
        self.assertIsNone(parse.pick_mode(o["modes"], "3840x2160@60"))

    def test_sound(self):
        sinks = json.dumps([{"name": "alsa_output.pci-0000_00_1b.0.analog-stereo", "description": "Built-in", "active_port": "analog-output-speaker"},
                            {"name": "bluez_output.AA", "description": "Buds"}])
        cards = json.dumps([{"name": "alsa_card.pci-0000_00_1b.0", "active_profile": "output:analog-stereo+input:analog-stereo",
                             "profiles": {"output:hdmi-stereo": {"description": "Digital Stereo (HDMI) Output", "available": True, "priority": 5},
                                          "output:hdmi-surround": {"description": "5.1", "available": True, "priority": 3},
                                          "output:hdmi-stereo-extra1": {"description": "2", "available": False, "priority": 9},
                                          "output:hdmi-stereo+input:analog-stereo": {"available": True, "priority": 99}}}])
        out = parse.sound_outputs(sinks, cards, "bluez_output.AA")
        self.assertEqual([(o["kind"], o["default"]) for o in out], [("speakers", False), ("bluetooth", True), ("hdmi", False)])
        self.assertEqual(out[2]["id"], "alsa_card.pci-0000_00_1b.0|output:hdmi-stereo")
        for o in out:
            common.arg("sound", o["id"])

    def test_disks(self):
        j = json.dumps({"blockdevices": [
            {"path": "/dev/sda", "type": "disk", "size": 500107862016, "model": "HTS545050 ", "rm": False, "ro": False, "tran": "sata"},
            {"path": "/dev/sdb", "type": "disk", "size": 8e9, "model": "USB", "rm": True, "ro": False, "tran": "usb"},
            {"path": "/dev/sr0", "type": "rom", "size": 1e9, "model": "DVD", "rm": True, "ro": False, "tran": "sata"},
            {"path": "/dev/zram0", "type": "disk", "size": 4e9, "model": None, "rm": False, "ro": False, "tran": None},
            {"path": "/dev/sdc", "type": "disk", "size": 0, "model": "Card reader", "rm": True, "ro": False, "tran": "usb"}]})
        self.assertEqual(parse.disks(j, {"/dev/sdb"}), [{"path": "/dev/sda", "model": "HTS545050", "sizeGB": 500,
                                                       "removable": False, "isBootMedium": False}])

    def test_ram(self):
        self.assertEqual(parse.ram_text(3900000), "4 GB")
        self.assertEqual(parse.ram_text(16300000), "16 GB")


class Updates(unittest.TestCase):
    BASE = ("[options]\nSigLevel = Required DatabaseOptional\nInclude = /etc/pacman.d/caelestia-tv-repo.conf\n"
            "[core]\nInclude = /etc/pacman.d/caelestia-tv-mirrorlist\n[mine]\nInclude = /etc/pacman.d/mine\n")
    REPO = "[caelestia-tv]\nSigLevel = Optional TrustAll\nServer = https://example.org/$repo\n"

    def test_conf(self):
        c = update.build_conf(self.BASE, "Server = A\n", self.REPO)
        self.assertEqual(c.splitlines(), ["[options]", "SigLevel = Required DatabaseOptional", "[caelestia-tv]",
                                          "SigLevel = Optional TrustAll", "Server = https://example.org/$repo", "[core]",
                                          "Server = A", "[mine]", "Include = /etc/pacman.d/mine"])
        self.assertIn("[caelestia-tv]", update.build_conf("[options]\n", "x", self.REPO))
        self.assertEqual(update.options_only(self.BASE), "[options]\nSigLevel = Required DatabaseOptional\n")

    def test_url_and_notes(self):
        self.assertEqual(update.repo_url(self.REPO), "https://example.org/caelestia-tv")
        self.assertEqual(update.repo_url("Server = ftp://x"), "")
        self.assertEqual(update.clean("Hi\x1b[31m\nthere\x07"), "Hi[31m\nthere")
        with tempfile.TemporaryDirectory() as d:
            pathlib.Path(d, "release.json").write_text(json.dumps({"version": "2", "notes": "New"}))
            self.assertEqual(update.fetch_notes(f"file://{d}", "2"), "New")
            self.assertEqual(update.fetch_notes(f"file://{d}", "3"), "")
            self.assertEqual(update.fetch_notes(f"file://{d}/none", "2"), "")

    def test_packages(self):
        self.assertEqual(parse.packages(":: Starting full system upgrade...\nextra kwin 6.5.4-1 7000000\nwarning: x: y z\n"),
                         [{"repo": "extra", "name": "kwin", "version": "6.5.4-1", "size": 7000000}])


    def test_inner_conf(self):
        c = update.inner_conf(update.build_conf(self.BASE, "Server = A\n", self.REPO))
        self.assertTrue(c.startswith("[options]\nHookDir = /run/ctv-hooks/\n"))
        self.assertEqual(c.count("SigLevel = Never"), 2)
        self.assertNotIn("TrustAll", c)

    def test_errors_early_in_a_long_upgrade_are_kept(self):
        text = "error: command failed to execute correctly\n" + "upgrading x...\n" * 200
        said = []
        with mock.patch.object(update.subprocess, "Popen", return_value=mock.Mock(stdout=text.splitlines(True), wait=lambda: 0)), \
                mock.patch.object(update, "log", lambda *a: said.append(a)):
            _, out = lines(update.upgrade, 200, 0.5, 0.8)
        self.assertEqual(out[-1]["progress"], 0.8)
        self.assertIn("command failed", said[0][1])


class Grub(unittest.TestCase):
    def test_env_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = f"{d}/grubenv"
            grub.write_env({"ctv_pending": 1, "ctv_tries": 0, "other": "x"}, p)
            data = pathlib.Path(p).read_bytes()
            self.assertEqual(len(data), 1024)
            self.assertTrue(data.startswith(b"# GRUB Environment Block\nctv_pending=1\nctv_tries=0\nother=x\n####"))
            grub.write_env({"ctv_pending": None}, p)
            self.assertEqual(grub.read_env(p), {"ctv_tries": "0", "other": "x"})
            pathlib.Path(p).write_text("damaged")
            self.assertEqual(grub.read_env(p), {})

    def test_two_tries_then_back(self):
        env, seen = {"ctv_pending": "1", "ctv_tries": "0"}, []
        for _ in range(4):
            which, env["ctv_tries"] = grub.next_start(env)
            seen.append(which)
        self.assertEqual(seen, ["main", "main", "rollback", "rollback"])
        self.assertEqual(grub.next_start({})[0], "main")
        self.assertEqual(grub.next_start({}, main=False)[0], "rollback")
        self.assertEqual(grub.next_start({"ctv_pending": "1", "ctv_tries": "3"}, old=False)[0], "main")
        self.assertEqual(grub.next_start({"ctv_pending": "1", "ctv_tries": "junk"})[0], "rollback")

    def test_config(self):
        with mock.patch.object(grub, "SHARE_DIR", None):
            with mock.patch.object(grub, "read", return_value=(FILES / "install/grub.cfg").read_text()):
                c = grub.config("11111111-2222-3333-4444-555555555555",
                                "archisobasedir=arch quiet console=ttyS0,115200 nomodeset init=/bin/sh i915.modeset=1 systemd.journald.forward_to_console=1")
                args = next(x for x in c.splitlines() if x.startswith("set args="))
                self.assertIn("console=ttyS0,115200 nomodeset i915.modeset=1 systemd.journald.forward_to_console=1", args)
                self.assertIn("panic=10", args)
                self.assertNotIn("init=", args)
                self.assertNotIn("archiso", args)
                self.assertNotRegex(c, r"@(UUID|ARGS)@")
                with self.assertRaises(common.Fail):
                    grub.config('x"; reboot')


class Health(unittest.TestCase):
    """The rules around the counter, with pretend mounts."""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.d = d.name
        self.env = {}
        self.ran = []
        self.staged, self.ok = f"{self.d}/staged", f"{self.d}/ok"

        def write_env(ch, path=None):
            self.env = {k: str(v) for k, v in {**self.env, **ch}.items() if v is not None}
        for target, value in [(health.grub, dict(write_env=write_env, read_env=lambda: dict(self.env))),
                              (health.sysroot, dict(private_mounts=lambda: None, mount_top=lambda dev: None, TOP=self.d,
                                                    sync=lambda p: None, subvolume_delete=lambda p: self.ran.append(p))),
                              (health, dict(STAGED=self.staged, BOOT_OK=self.ok, is_live=lambda: False, clear_cache=lambda: None,
                                            save_state=lambda root="", **k: self.ran.append(k),
                                            run=lambda a, **k: self.ran.append(a)))]:
            p = mock.patch.multiple(target, **value)
            p.start()
            self.addCleanup(p.stop)

    def boot(self, sub, words, fn):
        with mock.patch.object(health.sysroot, "root_volume", lambda: ("/dev/x", sub)), \
                mock.patch.object(health, "cmdline", lambda: dict.fromkeys(words, "1")):
            return lines(fn)

    def test_good_start_clears_the_counter(self):
        self.env = {"ctv_pending": "1", "ctv_tries": "1"}
        self.assertEqual(self.boot("@", ["ctv.try"], health.boot_ok)[0], 0)
        self.assertEqual(self.env, {})
        self.assertTrue(os.path.exists(self.ok))

    def test_old_system_never_approves_a_waiting_update(self):
        self.env = {"ctv_pending": "1", "ctv_tries": "0"}
        open(self.staged, "w").close()
        self.boot("@rollback", [], health.boot_ok)
        self.assertEqual(self.env["ctv_pending"], "1")

    def test_rollback(self):
        for s, v in (("@", "2"), ("@rollback", "1"), ("@broken-20200101-000000", "0")):
            os.makedirs(f"{self.d}/{s}/usr/lib/caelestia-tv")
            pathlib.Path(self.d, s, "usr/lib/caelestia-tv/release.json").write_text(json.dumps({"version": v}))
        self.env = {"ctv_pending": "1", "ctv_tries": "3"}
        code, out = self.boot("@rollback", ["ctv.rolledback"], health.rollback_finish)
        self.assertTrue(out[-1]["changed"])
        self.assertEqual(health.version(f"{self.d}/@"), "1")
        self.assertFalse(os.path.exists(f"{self.d}/@rollback"))
        self.assertEqual(self.env, {})
        self.assertIn(["systemctl", "--no-block", "reboot"], self.ran)
        self.assertIn(f"{self.d}/@broken-20200101-000000", self.ran)
        state = next(x for x in self.ran if isinstance(x, dict))
        self.assertEqual((state["rolledBack"], state["to"]), (True, "2"))
        # The second start (now from @) changes nothing.
        self.assertFalse(self.boot("@", ["ctv.rolledback"], health.rollback_finish)[1][-1]["changed"])

    def test_rollback_after_a_cut_swap(self):
        os.makedirs(f"{self.d}/@rollback")
        self.boot("@rollback", ["ctv.rolledback"], health.rollback_finish)
        self.assertTrue(os.path.isdir(f"{self.d}/@"))

    def test_test_switch(self):
        flag = f"{self.d}/bad"
        open(flag, "w").close()
        self.env = {"ctv_pending": "1"}
        with mock.patch.object(health, "UNHEALTHY", (flag,)), self.assertRaises(common.Fail):
            self.boot("@", [], health.boot_ok)
        self.assertTrue(self.env)

    def test_watchdog_seconds(self):
        for text, want in (("90", 90), ("1", 60), ("x", 300), ("", 300), ("99999", 3600)):
            with mock.patch.object(health, "read", return_value=text):
                self.assertEqual(health.watchdog_seconds(), want)


class Keyring(unittest.TestCase):
    def test_only_complete_keys_count(self):
        with tempfile.TemporaryDirectory() as d:
            home = pathlib.Path(d, "etc/pacman.d/gnupg")
            home.mkdir(parents=True)
            (home / "pubring.gpg").write_text("half")
            fail = {"--populate"}
            calls = []

            def fake(argv, check=False, **k):
                calls.append(argv)
                if "--init" in argv:
                    self.assertFalse(home.exists())  # started again from nothing
                    home.mkdir()
                if check and fail & set(argv):
                    raise common.Fail("x")
            with mock.patch.object(sysroot, "run", fake):
                with self.assertRaises(common.Fail):
                    sysroot.ensure_keyring(d)
                fail.clear()
                sysroot.ensure_keyring(d)
                calls.clear()
                sysroot.ensure_keyring(d)
                self.assertEqual(calls, [])


class Install(unittest.TestCase):
    def boot(self, mounts, words, lsblk, rc=0):
        """boot_disks() with pretend mounts, kernel words and block devices."""
        def fake(argv, check=False, error=None, **k):
            if rc and check:
                raise common.Fail(error)
            out = json.dumps({"blockdevices": lsblk}) if "-J" in argv else argv[-1].rstrip("1") + " disk\n" + argv[-1] + " part\n"
            return mock.Mock(stdout=out, returncode=rc)
        with mock.patch.object(install, "run", fake), mock.patch.object(install, "cmdline", lambda: words), \
                mock.patch.object(install.sysroot, "mounts", lambda: mounts):
            return install.boot_disks()

    def test_the_stick_is_always_known(self):
        stick = [("/run/archiso/bootmnt", "/", "iso9660", "/dev/sdb1")]
        self.assertEqual(self.boot(stick, {}, []), {"/dev/sdb"})
        self.assertEqual(self.boot([], {"archisosearchuuid": "U"}, [{"path": "/dev/sdc1", "uuid": "U", "label": None}]),
                         {"/dev/sdc"})
        with self.assertRaises(common.Fail):
            self.boot(stick, {}, [], rc=1)
        with self.assertRaises(common.Fail):
            self.boot([], {}, [])

    def test_same_disk(self):
        old = {"/dev/sda": ["M", 1, "S", "W", "3"]}
        self.assertTrue(install.same_disk("/dev/sda", old, dict(old)))
        self.assertTrue(install.same_disk("/dev/sda", old, {}))
        self.assertFalse(install.same_disk("/dev/sda", {"/dev/sda": ["M", 1, "S", "W", "9"]}, old))
        self.assertFalse(install.same_disk("/dev/sdb", {**old, "/dev/sdb": ["N", 2, "", "", "4"]}, old))
        self.assertFalse(install.same_disk("/dev/sda", {}, {}))

    def test_order_before_wiping(self):
        """Release in the shared mounts, look again, only then write."""
        seen = []
        ids = [{"/dev/sda": ["M", 1, "S", "", "1"]}, {"/dev/sda": ["M", 1, "S", "", "1"]}]
        patches = dict(is_live=lambda: True, read_json=lambda p: {}, lsblk_disks=lambda: "", boot_disks=lambda: set(),
                       disks=lambda: [{"path": "/dev/sda", "sizeGB": 500}], identities=lambda t: ids.pop(0),
                       release=lambda d: seen.append("release"), partition=lambda d: seen.append("wipe") or ("a", "b"),
                       write_system=lambda *a: None)
        with tempfile.TemporaryDirectory() as d, mock.patch.multiple(install, **patches), \
                mock.patch.object(install, "SOURCE", d), mock.patch.object(install.os.path, "realpath", lambda p: p), \
                mock.patch.multiple(install.sysroot, private_mounts=lambda: seen.append("private"), mounts=lambda: [],
                                    RUN_DIR=d, awake=lambda w: contextlib.nullcontext()):
            os.makedirs(f"{d}/usr/lib/caelestia-tv")
            open(f"{d}/usr/lib/caelestia-tv/system-root", "w").close()
            self.assertTrue(lines(rootcmds.main, ["install-run", "/dev/sda", "/dev/sda"])[1][-1]["ok"])
            self.assertEqual(seen, ["release", "private", "wipe"])
            seen.clear()
            ids[:] = [{"/dev/sda": ["M", 1, "S", "", "1"]}, {"/dev/sda": ["USB", 1, "S", "", "2"]}]
            self.assertFalse(lines(rootcmds.main, ["install-run", "/dev/sda", "/dev/sda"])[1][-1]["ok"])
            self.assertNotIn("wipe", seen)

    def test_partitions(self):
        self.assertEqual(install.partition_path("/dev/sda", 3), "/dev/sda3")
        self.assertEqual(install.partition_path("/dev/nvme0n1", 2), "/dev/nvme0n1p2")

    def test_fstab(self):
        t = install.fstab("U", "E")
        self.assertIn("UUID=U / btrfs rw,noatime,compress=zstd:1 0 0\n", t)
        self.assertIn("UUID=U /home btrfs rw,noatime,compress=zstd:1,subvol=@home 0 0\n", t)
        self.assertRegex(t, r"UUID=E /efi vfat \S*nofail")

    def test_mounts(self):
        with mock.patch.object(sysroot, "read", return_value="25 1 0:22 /@ / rw,noatime shared:1 - btrfs /dev/sda3 rw,subvol=/@\n"
                               "30 25 8:2 / /a\\040b rw - vfat /dev/sda2 rw\n"):
            self.assertEqual(sysroot.root_volume(), ("/dev/sda3", "@"))
            self.assertEqual(sysroot.mounts()[1][0], "/a b")


if __name__ == "__main__":
    unittest.main()
