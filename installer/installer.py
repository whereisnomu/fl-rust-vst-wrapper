"""Per-user FL Rust Wrapper installer and menu synchronizer."""
import ctypes
from contextlib import ExitStack, contextmanager
import msvcrt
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
from bundle_install import (FileChanges, atomic_write, begin_update, install_bundle,
                            recover_update, verify_payload)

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


def validate_payload():
    verify_payload(PAYLOAD, [module.name for module in MODULES])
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


def retire_startup(link, backup):
    """Retain a backup and leave other applications' shortcuts untouched."""
    if not link.exists():
        return
    script = r"""
$s = New-Object -ComObject WScript.Shell
$l = $s.CreateShortcut($env:FLRW_LINK)
if ($env:FLRW_OLD -eq '1') {
    if (([IO.Path]::GetFileName($l.TargetPath) -ieq 'pythonw.exe') -and
        ($l.Arguments -match '^".*\\menu_watch\.pyw" ".*\\FL Rust Menu\.lnk"$')) { exit 0 }
} elseif ($l.TargetPath.StartsWith($env:FLRW_APP + '\', [StringComparison]::OrdinalIgnoreCase) -and
          ([IO.Path]::GetFileName($l.TargetPath) -ieq 'FL-Rust-Wrapper-Setup.exe') -and
          ($l.Arguments -eq '--watch')) { exit 0 }
exit 2
"""
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                            env=dict(os.environ, FLRW_LINK=str(link), FLRW_APP=str(APP),
                                     FLRW_OLD="0" if link == LINK else "1"),
                            creationflags=subprocess.CREATE_NO_WINDOW, timeout=30)
    if result.returncode == 2:
        return
    result.check_returncode()
    backup.mkdir(parents=True, exist_ok=True)
    if (backup / link.name).exists():
        raise ValueError("Shortcut backup already exists")
    shutil.move(str(link), str(backup / link.name))


def retire_watchers(files, backup):
    links = (LINK, STARTUP / "FL Rust Menu.lnk")
    for link in links:
        files.run((link,), lambda: retire_startup(link, backup))
    if not any((backup / link.name).is_file() for link in links):
        return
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


@contextmanager
def update_lock():
    # Windows closes the handle (and releases the byte lock) on process death.
    APP.mkdir(parents=True, exist_ok=True)
    with (APP / "update.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise RuntimeError("Профиль занят. Повторите после завершения обновления меню.") from exc
        yield


def prepare_runtime():
    source = Path(sys.executable)
    if source.resolve() == EXE.resolve():
        return
    EXE.parent.mkdir(parents=True, exist_ok=True)
    expected = digest(source)
    if not EXE.exists():
        # Never leave an incomplete executable at the path used by the session helper.
        import tempfile
        with tempfile.NamedTemporaryFile(dir=EXE.parent, delete=False) as stream:
            temp = Path(stream.name)
        try:
            shutil.copy2(source, temp)
            if digest(temp) != expected:
                raise ValueError("Incomplete runtime copy")
            temp.rename(EXE)
        finally:
            temp.unlink(missing_ok=True)
    if EXE.resolve() != EXE.absolute() or digest(EXE) != expected:
        raise ValueError(f"Unexpected runtime contents: {EXE}")


@update_lock()
def install():
    validate_payload()
    if not idle():
        raise ValueError("Close FL Studio before installing.")
    journal = APP / "pending-install.json"
    recover_update(journal, MODULES)
    prepare_runtime()
    # Existing bundles are backed up before replacement. Reject unrecognized directories.
    backup = APP / ("backup-" + time.strftime("%Y%m%d-%H%M%S"))
    if backup.exists():
        raise ValueError("Backup already exists. Retry in a second.")
    for mod in MODULES:
        if mod.exists() and not all((mod / "Contents/x86_64-win" / n).is_file()
                                   for n in (mod.name, "fl-wrapper-worker.exe")):
            raise ValueError("Unrecognized bundle: " + str(mod))
    backup.mkdir(parents=True)
    applied = []
    files = FileChanges()
    recorded = begin_update(journal, backup, MODULES, PAYLOAD)
    try:
        with ExitStack() as bundles:
            for mod in MODULES:
                bundles.enter_context(install_bundle(PAYLOAD / mod.name, mod, backup / mod.name,
                                                     recorded[mod.name]))
            for kind, module in zip(KINDS, MODULES):
                entry = DB / "Installed" / kind / "VST3" / (module.stem + ".fst")
                files.run((entry, entry.with_suffix(".nfo"), DB / "Installed/.Plugins.ini"),
                          lambda kind=kind: menu.register(DB / kind))
            plans, skipped = menu.bulk(DB, BACK)
            if not idle():
                raise ValueError("Close FL Studio before updating the menu.")
            menu.apply(plans)
            applied = [p for p in plans if p[3] != p[4]]
            marker = APP / "active-runtime.txt"
            files.run((marker,), lambda: atomic_write(marker, str(EXE).encode()))
            retire_watchers(files, backup)
            inventory = APP / "installed.json"
            files.run((inventory,), lambda: atomic_write(inventory, json.dumps(
                {name: pair[1] for name, pair in recorded.items()}, indent=2).encode()))
            journal.unlink()
    except Exception:
        try:
            for path, _, _, before, after in reversed(applied):
                if path.read_bytes() == after:
                    menu.replace(path, after, before)
        finally:
            files.rollback()
        recover_update(journal, MODULES)
        raise
    return sum(p[0] not in skipped for p in plans), len(skipped), backup


def runtime_is_active():
    try:
        return EXE.is_file() and (APP / "active-runtime.txt").read_text(encoding="utf-8") == str(EXE)
    except OSError:
        return False


def sync_menu():
    with update_lock():
        if (APP / "pending-install.json").exists():
            raise RuntimeError("Установка прервана. Закройте FL Studio и повторите установку.")
        if not runtime_is_active() or not idle():
            return False
        plans = menu.auto_plans(DB, BACK)
        if not runtime_is_active() or not idle():
            return False
        menu.apply(plans)
        return True


def sync_once():
    if not runtime_is_active():
        return
    try:
        # A concurrent FL session prevents writes. Its helper will run on exit.
        if sync_menu():
            (APP / "last-sync.txt").write_text(time.strftime("%Y-%m-%d %H:%M:%S"), encoding="utf-8")
    except Exception:
        with (APP / "sync.log").open("a", encoding="utf-8") as log:
            traceback.print_exc(file=log)
        raise


@update_lock()
def restore_menu():
    if not idle():
        raise ValueError("Close FL Studio before restoring the menu.")
    recover_update(APP / "pending-install.json", MODULES)
    conflicts = []
    plans = menu.recovery(DB, BACK, native=True, conflicts=conflicts)
    if not idle():
        raise ValueError("Close FL Studio before restoring the menu.")
    files = FileChanges()
    try:
        retire_watchers(files, APP / ("restore-" + time.strftime("%Y%m%d-%H%M%S")))
        marker = APP / "active-runtime.txt"
        files.run((marker,), lambda: marker.unlink(missing_ok=True))
        menu.apply(plans)
    except Exception:
        files.rollback()
        raise
    return conflicts


def main():
    if "--self-test" in sys.argv:
        validate_payload()
        if "--report" in sys.argv:
            path = Path(sys.argv[sys.argv.index("--report") + 1])
            path.write_text(json.dumps(verify_payload(PAYLOAD, [m.name for m in MODULES]),
                                       sort_keys=True), encoding="utf-8")
        return
    if sys.argv[1:] in (["--sync-once"], ["--install-session"]):
        try:
            if sys.argv[1] == "--sync-once":
                sync_once()
            else:
                install()
        except Exception:
            if sys.argv[1] == "--install-session":
                APP.mkdir(parents=True, exist_ok=True)
                (APP / "install-error.log").write_text(traceback.format_exc(), encoding="utf-8")
            raise SystemExit(1) from None
        return
    if "--watch" in sys.argv:
        return  # obsolete login shortcut
    import tkinter as tk
    from tkinter import messagebox
    root = tk.Tk()
    root.withdraw()
    restore_requested = "--restore-menu" in sys.argv
    interrupted = (APP / "pending-install.json").exists()
    if not restore_requested and (interrupted or (APP / "installed.json").exists() or LINK.exists()):
        choice = messagebox.askyesnocancel(
            "FL Rust Wrapper",
            ("Установка прервана. Закройте FL Studio.\nДа — повторить установку." if interrupted
             else "Установленная версия обнаружена.\nДа — обновить.")
            + " Нет — вернуть штатное меню FL.\nОтмена — выйти."
        )
        if choice is None:
            return
        restore_requested = not choice
    if restore_requested:
        if messagebox.askokcancel("FL Rust Wrapper", "Вернуть исходное меню FL и остановить синхронизацию? Сначала закройте FL Studio."):
            try:
                conflicts = restore_menu()
                if conflicts:
                    names = "\n".join(p.stem for p in conflicts[:8])
                    messagebox.showwarning("FL Rust Wrapper",
                        f"Синхронизация отключена. Восстановлены проверенные пункты. Пропущено изменённых или неподтверждённых пунктов — {len(conflicts)}.\n{names}\nКопии в {BACK}")
                else:
                    messagebox.showinfo("FL Rust Wrapper", "Исходное меню восстановлено. Пакеты VST3 остаются для сохранённых проектов.")
            except Exception as exc:
                messagebox.showerror("FL Rust Wrapper", str(exc))
        return
    if not messagebox.askokcancel("FL Rust Wrapper", "Установить для текущего пользователя Windows?\nЗакройте FL Studio. Исходные избранные будут сохранены. После использования обёртки избранное обновляется при закрытии FL. Автозапуска с Windows нет."):
        return
    try:
        count, skipped, backup = install()
        messagebox.showinfo("FL Rust Wrapper", f"Установка завершена.\nОбновлено: {count}\nПропущено: {skipped}\nКопия: {backup}\nЗапустите FL Studio обычным способом.")
    except Exception as exc:
        APP.mkdir(parents=True, exist_ok=True)
        (APP / "install-error.log").write_text(traceback.format_exc(), encoding="utf-8")
        messagebox.showerror("FL Rust Wrapper", str(exc) + "\nSee " + str(APP / "install-error.log"))


if __name__ == "__main__":
    main()
