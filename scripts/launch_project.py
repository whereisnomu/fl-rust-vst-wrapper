"""Project handling for the optional Windows shortcut."""
from pathlib import Path
import os

from menu_bridge import CID, FX_CID, MODULE, FX_MODULE, intact, parse
from recover_native import recover_all, require


def prepare(source, confirm, reinstall=None):
    source = source.resolve(strict=True)
    require(source.suffix.lower() == ".flp" and source.is_file(), "Ожидается файл .flp")
    instruments, effects = intact(MODULE), intact(FX_MODULE)
    if instruments and effects:
        return source
    data = source.read_bytes()
    if (instruments or CID not in data) and (effects or FX_CID not in data):
        return source
    if reinstall:
        modules = [module for cid, module, ok in
                   ((CID,MODULE,instruments),(FX_CID,FX_MODULE,effects))
                   if not ok and cid in data]
        if reinstall(modules):
            require(all(intact(m) for m in modules), "Incomplete wrapper installation")
            return source
    root = Path(os.environ["LOCALAPPDATA"])/"FLWrapperTest/menu-originals"
    favourites = []
    paths = []
    if not instruments and CID in data:
        paths.extend(("Instrument/Kontakt 8.fst", "Odin III.fst"))
    if not effects and FX_CID in data:
        paths.append("Effects/Fx-Tools/kHs Gain.fst")
    for rel in paths:
        backup = root/rel
        if not backup.is_file():
            continue
        favourite = backup.read_bytes()
        native = Path(parse(favourite)[1][55].decode())
        if native.is_absolute() and native.exists():
            favourites.append(favourite)
    missing = tuple(k for k, ok in ((CID, instruments), (FX_CID, effects)) if not ok)
    converted = recover_all(data, favourites, missing=missing)
    if not confirm(source):
        return None
    require(source.read_bytes() == data, "Проект изменился во время проверки")
    for number in range(1, 1000):
        label = "Native" if number == 1 else f"Native {number}"
        destination = source.with_name(f"{source.stem} ({label}).flp")
        try:
            stream = destination.open("xb")
        except FileExistsError:
            continue
        with stream:
            stream.write(converted)
            stream.flush()
            os.fsync(stream.fileno())
        require(destination.read_bytes() == converted, "Не удалось проверить копию")
        return destination
    raise FileExistsError("Нет свободного имени для копии")
