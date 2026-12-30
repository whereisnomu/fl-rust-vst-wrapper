"""Shortcut target. Accept one FLP dropped on the shortcut."""
import ctypes
import os
from pathlib import Path
import subprocess
import sys

from launch_project import prepare
from menu_bridge import main, install_module

FL = r"C:\Program Files\Image-Line\FL Studio 2026\FL64.exe"


def confirm(source):
    return ctypes.windll.user32.MessageBoxW(None,
        f"{source.name}\n\nRust Wrapper недоступен. Создать и открыть рядом копию "
        "со штатным Fruity Wrapper для плагинов с отсутствующим модулем Rust? Оригинал сохранится.\n\n"
        "Выберите «Да» только для доверенного проекта без автоматизации и привязок "
        "параметров плагинов. Они не переносятся.",
        "FL Studio — восстановление VST3", 0x134) == 6


def reinstall(modules):
    answer = ctypes.windll.user32.MessageBoxW(None,
        "Проект использует отсутствующий Rust Wrapper. Восстановить нужные модули "
        "из локальной сборки dist и открыть оригинал? Меню останется штатным.\n\n"
        "Да — восстановить мост. Нет — проверить возможность создания штатной копии. "
        "Отмена — выйти.",
        "FL Studio — восстановление проекта", 0x123)
    if answer == 2:
        raise SystemExit(0)
    if answer != 6:
        return False
    for module in modules:
        install_module(module)
    return True


def start(args):
    if len(args) > 1:
        raise ValueError("Перетащите один проект FLP.")
    processes = subprocess.check_output(["tasklist.exe", "/fo", "csv", "/nh"],
        creationflags=subprocess.CREATE_NO_WINDOW, timeout=10).lower()
    idle = not any(name in processes for name in (b'"fl64.exe",', b'"fl.exe",'))
    if idle:
        main(["repair"])
    if not args:
        os.startfile(FL)
        return
    project = prepare(Path(args[0]), confirm, reinstall if idle else None)
    if project is not None:
        os.startfile(FL, arguments=subprocess.list2cmdline([str(project)]))


if __name__ == "__main__":
    try:
        start(sys.argv[1:])
    except (Exception, SystemExit) as exc:
        if isinstance(exc,SystemExit) and exc.code == 0:
            raise
        ctypes.windll.user32.MessageBoxW(None,
            f"Запуск отменён. Исходный проект сохранён.\n{exc}\n"
            "Для неподдерживаемых проектов восстановите модули Rust Wrapper.",
            "FL Rust Wrapper", 16)
