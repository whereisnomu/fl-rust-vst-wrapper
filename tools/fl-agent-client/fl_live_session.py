"""Temporarily redirect FL user data to a new test profile on Windows.

Run 'hold' in a hidden background process with FL closed. Close the test FL
session and create stop.flag to restore the original registry value. A
crashed guardian can be recovered with 'restore' after closing FL.
"""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
import winreg

SHARED = r"Software\Image-Line\Shared\Paths"
MIDI = r"Software\Image-Line\FL Studio 26\Devices\MIDI input"
VALUE = "Shared data"


def fl_running():
    result = subprocess.run(
        ["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True,
        creationflags=subprocess.CREATE_NO_WINDOW, check=True,
    )
    return any(line.casefold().startswith(('"fl64.exe"', '"fl.exe"'))
               for line in result.stdout.splitlines())


def shared_value():
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, SHARED) as key:
        return winreg.QueryValueEx(key, VALUE)


def set_shared(value, kind):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, SHARED, 0,
                        winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, VALUE, 0, kind, value)


def restore(control):
    if fl_running():
        raise RuntimeError("Close FL Studio before restoring its data path")
    state = json.loads((control / "session.json").read_text(encoding="utf-8"))
    current, kind = shared_value()
    if current == state["profile"] and kind == winreg.REG_SZ:
        set_shared(state["original"], state["kind"])
    elif (current, kind) != (state["original"], state["kind"]):
        raise RuntimeError("Shared data changed independently; restore manually")
    (control / "restored.json").write_text(json.dumps({"restored": True}), encoding="utf-8")


def hold(control):
    if fl_running():
        raise RuntimeError("Close FL Studio before starting the test")
    if control.exists():
        raise RuntimeError("Control directory already exists; choose a fresh path")
    original, kind = shared_value()
    if kind != winreg.REG_SZ or not isinstance(original, str):
        raise RuntimeError("Unexpected Shared data value")
    source = Path(original) / "FL Studio" / "Settings" / "Hardware"
    bridge = source / "fLMCP Bridge" / "device_FLStudioMCP.py"
    tune = source / "FLTune Support" / "device_fltune.py"
    if not bridge.is_file() or not tune.is_file():
        raise RuntimeError("Install both controller scripts before testing")
    # Reuse only the exact assignments installed by this integration.
    missing = []
    assignments = (("fLMCP", "fLMCP Bridge"), ("FLTune-Midi", "FLTune Support"))
    for port, folder in assignments:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, MIDI + "\\" + port) as key:
                for name, value in (("Type", "-3"), ("ScriptFolder", folder), ("Enabled", "1")):
                    if winreg.QueryValueEx(key, name) != (value, winreg.REG_SZ):
                        raise RuntimeError("Different MIDI assignment already exists: " + port)
        except FileNotFoundError:
            # A partially populated key must never be overwritten.
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, MIDI + "\\" + port):
                    raise RuntimeError("Incomplete MIDI assignment: " + port)
            except FileNotFoundError:
                missing.append((port, folder))
    control.mkdir(parents=True, exist_ok=False)
    profile = control / "test-profile"
    hardware = profile / "FL Studio" / "Settings" / "Hardware"
    (hardware / "fLMCP Bridge").mkdir(parents=True)
    (hardware / "FLTune Support").mkdir()
    shutil.copyfile(bridge, hardware / "fLMCP Bridge" / bridge.name)
    script = tune.read_text(encoding="utf-8")
    script, count = re.subn(r"^INSTALLED_IN = .*$",
                           lambda _: "INSTALLED_IN = " + ascii(str(hardware / "FLTune Support")),
                           script, count=1, flags=re.MULTILINE)
    if count != 1:
        raise RuntimeError("Unexpected FLTune script format")
    (hardware / "FLTune Support" / tune.name).write_text(script, encoding="utf-8")
    state = {"original": original, "kind": kind, "profile": str(profile)}
    (control / "session.json").write_text(json.dumps(state), encoding="utf-8")
    # These are new persistent assignments to the already installed scripts.
    for port, folder in missing:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, MIDI + "\\" + port) as key:
            for name, value in (("Type", "-3"), ("ScriptFolder", folder), ("Enabled", "1")):
                winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)
    try:
        set_shared(str(profile), winreg.REG_SZ)
        (control / "ready.json").write_text(json.dumps({"profile": str(profile)}), encoding="utf-8")
        # Never restore while FL is open. The guardian also handles a missed stop.
        deadline = time.monotonic() + 600
        while True:
            if (control / "stop.flag").exists() or time.monotonic() >= deadline:
                if not fl_running():
                    break
            time.sleep(2)
    finally:
        if not fl_running():
            restore(control)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("hold", "restore"))
    parser.add_argument("control", type=Path)
    args = parser.parse_args()
    if not args.control.is_absolute():
        parser.error("control must be an absolute path")
    (hold if args.action == "hold" else restore)(args.control)
