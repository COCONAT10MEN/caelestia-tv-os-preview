#!/usr/bin/env python3
"""Stands in for caelestia-tv-system until tv-mode's own tools/fake-tv-system.py is there."""
import json, os, sys
a = sys.argv[1:]
r = {}
if a[:1] == ["info"]:
    r = dict(os="Caelestia TV", version="4.0.0", snapshot="2026-12-22", live=False, installed=True, hostname="tv",
             setupDone=os.environ.get("FAKE_SETUP", "no") != "yes", cpu="Intel Core i3-3217U", gpu="HD 4000", ram="4 GB")
elif a[:2] == ["update", "status"]:
    r = dict(pending=False, rolledBack=False)
elif a[:2] == ["update", "check"]:
    r = dict(available=False, current="4.0.0", latest="4.0.0", notes="", downloadMB=0, system=False)
elif a[:2] == ["wifi", "list"]:
    r = dict(networks=[dict(ssid="Home", signal=80, secure=True, connected=False, saved=False)])
elif a[:2] == ["time", "zones"]:
    r = dict(zones=["Africa/Cairo", "Europe/London"], current="Africa/Cairo", ntp=True)
print(json.dumps(dict(r, done=True, ok=True, error=None)))
