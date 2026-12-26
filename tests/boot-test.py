#!/usr/bin/env python3
"""Boot the ISO and look at it:  boot-test.py live|uefi ISO OUT"""
import sys
import time
import traceback

from vm import VM


def facts(vm):
    vm.say(vm.sh("free -m | head -2; systemd-analyze; systemctl --failed --no-legend; "
                 "ps -eo rss,comm --sort=-rss | head -8")[1])


def boot(vm):
    for t in (3, 5, 6):
        time.sleep(t)
        vm.shot("boot")
    vm.agent()
    vm.ready()
    time.sleep(6)
    vm.shot("tv")
    facts(vm)


def live(vm):
    boot(vm)
    vm.say("where:", vm.where())
    time.sleep(5)
    vm.shot("start")


def main():
    what, iso, out = sys.argv[1:4]
    vm = VM(what, out, iso=iso, uefi=what == "uefi")
    failed = []
    try:
        {"live": live, "uefi": boot}[what](vm)
    except Exception as e:
        traceback.print_exc()
        failed.append(str(e))
        vm.shot("failed")
        if vm.p.poll() is None:
            vm.say(vm.sh("systemctl status greetd --no-pager | tail -20; journalctl -b --no-pager | tail -80", 20)[1])
    finally:
        vm.stop()
    failed += vm.qml_errors()
    for f in failed:
        print("FAILED:", f)
    sys.exit(bool(failed))


if __name__ == "__main__":
    main()
