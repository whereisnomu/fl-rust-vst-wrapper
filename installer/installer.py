"""Per-user FL Rust Wrapper installer and menu synchronizer."""
import ctypes
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import traceback
import winreg

import menu_bridge as menu

APP = Path(os.environ["LOCALAPPDATA"]) / "FLRustWrapper"
BACK = Path(os.environ["LOCALAPPDATA"]) / "FLWrapperTest/menu-originals"
DB = Path.home() / "Documents/Image-Line/FL Studio/Presets/Plugin database"
STARTUP = Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs/Startup"
LINK = STARTUP / "FL Rust Wrapper.lnk"
EXE = APP / ("runtime-" + hashlib.sha256(Path(sys.executable).read_bytes()).hexdigest()[:16]) / "FL-Rust-Wrapper-Setup.exe"
MODULES = (menu.MODULE, menu.FX_MODULE)
KINDS = ("Generators", "Effects")
PAYLOAD = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent)) / "payload"


def idle():
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Image-Line\Shared\Paths") as key:
        if Path(winreg.QueryValueEx(key, "Shared data")[0]) != Path.home() / "Documents/Image-Line":
            raise ValueError("Unsupported FL profile location")
    tasks = subprocess.check_output(["tasklist.exe", "/fo", "csv", "/nh"],
                                    creationflags=subprocess.CREATE_NO_WINDOW, timeout=10).lower()
    return not any(x in tasks for x in (b'"fl64.exe",', b'"fl.exe",'))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def manifest(root):
    return {p.relative_to(root).as_posix(): digest(p) for p in root.rglob("*") if p.is_file()}


def validate_payload():
    for module in MODULES:
        root = PAYLOAD / module.name
        for name, machine in ((module.name, b"\x64\x86"), ("fl-wrapper-worker.exe", b"\x64\x86"),
                              ("fl-wrapper-worker-x86.exe", b"\x4c\x01")):
            data = (root / "Contents/x86_64-win" / name).read_bytes()
            if data[:2] != b"MZ" or len(data) < 64:
                raise ValueError("Invalid PE: " + name)
            off = int.from_bytes(data[60:64], "little")
            if data[off:off+6] != b"PE\0\0" + machine:
                raise ValueError("Unexpected architecture: " + name)
    return True


def shortcut():
    # PowerShell receives paths through environment variables, never script interpolation.
    script = r"""
$s = New-Object -ComObject WScript.Shell
$l = $s.CreateShortcut($env:FLRW_LINK)
if ((Test-Path -LiteralPath $env:FLRW_LINK) -and -not $l.TargetPath.StartsWith($env:FLRW_APP + '\', [StringComparison]::OrdinalIgnoreCase)) { throw 'Foreign startup shortcut' }
$l.TargetPath = $env:FLRW_EXE
$l.Arguments = '--watch'
$l.WorkingDirectory = $env:FLRW_APP
$l.Save()
"""
    env = dict(os.environ, FLRW_LINK=str(LINK), FLRW_EXE=str(EXE), FLRW_APP=str(APP))
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                   env=env, creationflags=subprocess.CREATE_NO_WINDOW, check=True, timeout=30)


def migrate_legacy_shortcut(backup):
    legacy = STARTUP / "FL Rust Menu.lnk"
    if not legacy.exists():
        return
    script = r"""
$s = New-Object -ComObject WScript.Shell
$l = $s.CreateShortcut($env:FLRW_LEGACY)
if ($l.Arguments -match 'menu_watch\.pyw') { exit 0 }
exit 2
"""
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                            env=dict(os.environ, FLRW_LEGACY=str(legacy)),
                            creationflags=subprocess.CREATE_NO_WINDOW, timeout=30)
    if result.returncode == 2:
        return
    result.check_returncode()
    shutil.move(str(legacy), str(backup / legacy.name))
    # The previous watcher exits when its shortcut disappears.
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenMutexW.restype = ctypes.c_void_p
    kernel.OpenMutexW.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    for _ in range(25):
        handle = kernel.OpenMutexW(0x00100000, False, r"Local\FLRustMenuSync")
        if not handle:
            return
        kernel.CloseHandle(handle)
        time.sleep(1)
    raise TimeoutError("Previous menu watcher did not stop.")


def install():
    validate_payload()
    if not idle():
        raise ValueError("Close FL Studio before installing.")
    # Existing bundles are backed up before replacement. Reject unrecognized directories.
    backup = APP / ("backup-" + time.strftime("%Y%m%d-%H%M%S"))
    if backup.exists():
        raise ValueError("Backup already exists. Retry in a second.")
    for mod in MODULES:
        if mod.exists() and not all((mod / "Contents/x86_64-win" / n).is_file()
                                   for n in (mod.name, "fl-wrapper-worker.exe")):
            raise ValueError("Unrecognized bundle: " + str(mod))
    backup.mkdir(parents=True)
    changed = []
    applied = []
    try:
        for mod in MODULES:
            source = PAYLOAD / mod.name
            saved = backup / mod.name
            if mod.exists():
                shutil.copytree(mod, saved)
            changed.append((mod, saved))
            shutil.copytree(source, mod, dirs_exist_ok=True)
            if manifest(source) != {k: v for k, v in manifest(mod).items() if k in manifest(source)}:
                raise ValueError("Bundle verification failed")
        for kind in KINDS:
            menu.register(DB / kind)
        plans, skipped = menu.bulk(DB, BACK)
        menu.apply(plans)
        applied = [p for p in plans if p[3] != p[4]]
        APP.mkdir(parents=True, exist_ok=True)
        if Path(sys.executable).resolve() != EXE.resolve():
            EXE.parent.mkdir(parents=True, exist_ok=True)
            if not EXE.exists():
                shutil.copy2(sys.executable, EXE)
        (APP / "active-runtime.txt").write_text(str(EXE), encoding="utf-8")
        shortcut()
        migrate_legacy_shortcut(backup)
        (APP / "installed.json").write_text(json.dumps({m.name: manifest(PAYLOAD/m.name) for m in MODULES}, indent=2))
    except Exception:
        for path, _, _, before, after in reversed(applied):
            if path.read_bytes() == after:
                menu.replace(path, after, before)
        for mod, saved in reversed(changed):
            if saved.exists():
                shutil.copytree(saved, mod, dirs_exist_ok=True)
            else:
                for src in (PAYLOAD / mod.name).rglob("*"):
                    if src.is_file():
                        dst = mod / src.relative_to(PAYLOAD / mod.name)
                        if dst.is_file() and digest(dst) == digest(src):
                            dst.unlink()
        raise
    subprocess.Popen([str(EXE), "--watch"], creationflags=subprocess.CREATE_NO_WINDOW)
    return len(plans), len(skipped), backup


def watch():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.restype = ctypes.c_void_p
    handle = kernel.CreateMutexW(None, False, r"Local\FLRustMenuSync")
    if not handle or ctypes.get_last_error() == 183:
        return
    previous = None
    APP.mkdir(parents=True, exist_ok=True)
    while LINK.exists() and (APP / "active-runtime.txt").read_text(encoding="utf-8") == str(EXE):
        try:
            state = (tuple(menu.intact(m) for m in MODULES), tuple(sorted(
                (str(p), p.stat().st_mtime_ns) for kind in KINDS for p in (DB/kind).rglob("*.fst"))))
            if state != previous and idle():
                plans = menu.auto_plans(DB, BACK)
                time.sleep(1)
                if idle() and LINK.exists():
                    menu.apply(plans)
                    previous = state
        except Exception:
            with (APP / "sync.log").open("a", encoding="utf-8") as log:
                traceback.print_exc(file=log)
        time.sleep(8)


def restore_menu():
    if not idle():
        raise ValueError("Close FL Studio before restoring the menu.")
    if LINK.exists():
        script = r"""
$s = New-Object -ComObject WScript.Shell
$l = $s.CreateShortcut($env:FLRW_LINK)
if (!$l.TargetPath.StartsWith($env:FLRW_APP + '\', [StringComparison]::OrdinalIgnoreCase)) { exit 2 }
"""
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                       env=dict(os.environ, FLRW_LINK=str(LINK), FLRW_APP=str(APP)),
                       creationflags=subprocess.CREATE_NO_WINDOW, check=True, timeout=30)
        LINK.unlink()
    plans = menu.recovery(DB, BACK, native=True)
    menu.apply(plans)


def main():
    if "--self-test" in sys.argv:
        validate_payload()
        return
    if "--watch" in sys.argv:
        watch()
        return
    import tkinter as tk
    from tkinter import messagebox
    root = tk.Tk()
    root.withdraw()
    if "--restore-menu" in sys.argv:
        if messagebox.askokcancel("FL Rust Wrapper", "Restore original FL favourites and stop menu sync? Close FL Studio first."):
            try:
                restore_menu()
                messagebox.showinfo("FL Rust Wrapper", "Original favourites restored. VST3 bundles remain installed.")
            except Exception as exc:
                messagebox.showerror("FL Rust Wrapper", str(exc))
        return
    if not messagebox.askokcancel("FL Rust Wrapper", "Install for the current Windows user?\nClose FL Studio first. Eligible VST favourites will use Rust Wrapper. Originals are backed up. Menu sync starts at sign-in."):
        return
    try:
        count, skipped, backup = install()
        messagebox.showinfo("FL Rust Wrapper", f"Installation complete.\nUpdated: {count}\nSkipped: {skipped}\nBackup: {backup}\nStart FL Studio normally.")
    except Exception as exc:
        APP.mkdir(parents=True, exist_ok=True)
        (APP / "install-error.log").write_text(traceback.format_exc(), encoding="utf-8")
        messagebox.showerror("FL Rust Wrapper", str(exc) + "\nSee " + str(APP / "install-error.log"))


if __name__ == "__main__":
    main()
