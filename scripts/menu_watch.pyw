"""User-session menu sync. Removing the startup shortcut stops the watcher."""
import ctypes
from datetime import datetime
import os
from pathlib import Path
import subprocess
import time
import winreg
import sys
from menu_bridge import auto_plans, apply, MODULE, FX_MODULE, intact

link = Path(sys.argv[1])
log = Path(__file__).resolve().parents[1]/"target/menu-sync.log"
data = Path.home()/"Documents/Image-Line"
db = data/"FL Studio/Presets/Plugin database"
backups = Path(os.environ["LOCALAPPDATA"])/"FLWrapperTest/menu-originals"


def record(message):
    with log.open("a",encoding="utf-8") as f:
        print(datetime.now().isoformat(timespec="seconds"),message,file=f)


def idle():
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER,r"Software\Image-Line\Shared\Paths") as key:
        if Path(winreg.QueryValueEx(key,"Shared data")[0])!=data:
            return False
    tasks = subprocess.check_output(["tasklist.exe","/fo","csv","/nh"],
        creationflags=subprocess.CREATE_NO_WINDOW,timeout=10).lower()
    return not any(name in tasks for name in (b'"fl64.exe",',b'"fl.exe",'))


def snapshot():
    return (intact(MODULE),intact(FX_MODULE),tuple(sorted(
        (p,p.stat().st_mtime_ns) for k in ("Generators","Effects")
        for p in (db/k).rglob("*.fst"))))


def watch():
    kernel = ctypes.WinDLL("kernel32",use_last_error=True)
    kernel.CreateMutexW.restype=ctypes.c_void_p
    handle=kernel.CreateMutexW(None,False,r"Local\FLRustMenuSync")
    if not handle or ctypes.get_last_error()==183:
        return
    record("started")
    previous=None
    while link.is_file():
        try:
            state=snapshot()
            if state!=previous and idle():
                plans=auto_plans(db,backups)
                if plans:
                    time.sleep(1)
                    if state!=snapshot() or not idle() or not link.is_file():
                        continue
                    apply(plans)
                record(f"applied={len(plans)}")
                previous=state
        except Exception as exc:
            record(repr(exc))
            time.sleep(30)
        time.sleep(8)
    record("stopped")


if __name__=="__main__":
    watch()
