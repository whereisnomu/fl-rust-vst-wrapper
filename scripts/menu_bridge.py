"""Build FL instrument and mixer favourites from plain FL VST2/VST3 database entries."""
from pathlib import Path
import struct
import os
from bundle_install import atomic_write

NAME = "FL Rust Wrapper"
MODULE = Path(os.environ["LOCALAPPDATA"])/"Programs/Common/VST3"/(NAME+".vst3")
CID = bytes.fromhex("57524c4610540101a174824101000001")

FX_NAME = NAME+" Effect"
FX_MODULE = MODULE.with_name(FX_NAME+".vst3")
FX_CID = bytes.fromhex("57524c4610540201a174824101000002")

# Classes requiring the stock route. Keep the upgrade/recovery path tested
# even when the current build has no quarantined classes.
NATIVE_EDITOR_IDS = frozenset()


def title_event(name):
    raw = (name+"\0").encode("utf-16-le")
    return b"\xcb"+varint(len(raw))+raw

def u32(n):
    return struct.pack("<I", n)

def chunk(tag, data):
    return u32(tag)+u32(len(data))+bytes(4)+data

def varint(n):
    return bytes([n]) if n < 128 else bytes([128 | (n & 127)]) + varint(n >> 7)

def parse(data, label=None, *, version=8):
    if data[:4] != b"FLhd" or data[14:22] != b"FLdt"+u32(len(data)-22):
        raise ValueError("invalid FL header")
    i = 22
    while i < len(data):
        start = i
        tag = data[i]
        i += 1
        if tag < 192:
            n = 1 << (tag // 64)
        else:
            n = 0
            for shift in range(0, 35, 7):
                if i >= len(data):
                    raise ValueError("truncated event")
                b = data[i]
                i += 1
                n |= (b & 127) << shift
                if b < 128:
                    break
            else:
                raise ValueError("invalid length")
        if i+n > len(data):
            raise ValueError("truncated data")
        if tag == 203 and label:
            data = data[:start]+title_event(label)+data[i+n:]
            i = start+len(title_event(label))
            continue
        if tag == 213:
            if i+n != len(data) or data[i:i+4] != u32(version):
                raise ValueError("only simple FL favourites supported")
            fields = {}
            j = i+4
            while j < len(data):
                if j+12 > len(data):
                    raise ValueError("short field")
                k, size = struct.unpack_from("<IQ", data, j)
                j += 12
                if k in fields or j+size > len(data):
                    raise ValueError("invalid field")
                fields[k] = data[j:j+size]
                j += size
            return data[:start], fields
        i += n
    raise ValueError("missing plugin")

def normalized(data, root, path, current=None):
    prefix, fields = parse(data)
    if 55 not in fields and (52 in fields or 51 in fields) and root.name in ("Effects","Generators"):
        if current is not None and current != data:
            # Recovery remains possible even after removal of Installed metadata.
            wrapped = parse(current)[1].get(53,b"")
            if wrapped[80:84] != u32(3) or wrapped[92:97] != b"FLRW\x02":
                raise ValueError("foreign state")
            n = int.from_bytes(wrapped[97:101],"little")
            fields[55] = wrapped[122:122+n]
        else:
            v2_index = 51 in fields
            index = root.parent/"Installed"/root.name/("VST" if v2_index else "VST3")/path.name
            if not index.is_file():
                raise ValueError("no installed match")
            record = parse(index.read_bytes())[1]
            keys = (50,51,54,56) if v2_index else (50,52,54)
            if not all(record.get(k)==fields.get(k) for k in keys) or 55 not in record:
                raise ValueError("different installed class")
            fields[55]=record[55]
    v2 = 51 in fields
    if v2:
        if not {2,50,51,54,55} <= fields.keys() or fields.keys()-{2,50,51,54,55,56}:
            raise ValueError("not a plain VST2 favourite")
        if len(fields[51])!=4 or not any(fields[51]) or fields[50] not in (bytes(16),u32(4)+bytes(12)):
            raise ValueError("invalid VST2 metadata")
        del fields[51]
        fields[50]=u32(8 if fields[50][0]==4 else 7)+bytes(12)
        fields[52]=bytes(16)
    body = u32(8)+b"".join(chunk(k,v) for k,v in fields.items())
    out = prefix+b"\xd5"+varint(len(body))+body
    return out[:18]+u32(len(out)-22)+out[22:], fields, v2


def bridge(data, module=None, require_target=True, label=None, legacy=False, vst2=False, component_state=b''):
    prefix, fields = parse(data, label)
    if not {2,50,52,54,55} <= fields.keys() or fields.keys()-{2,50,52,54,55,56}:
        raise ValueError("not a plain VST3 favourite")
    target = Path(fields[55].decode("utf8"))
    if target.parent.name == "x86_64-win" and target.parent.parent.name == "Contents":
        target = target.parents[2]
    if (not target.is_absolute() or target.suffix.lower() != (".dll" if vst2 else ".vst3")
            or target.stem.startswith("FL Rust Wrapper") or (require_target and not target.exists())):
        raise ValueError("unsupported target")
    effect = fields[50][:4] == u32(7)
    if len(fields[52]) != 16 or fields[50][:4] not in (u32(7), u32(8), bytes(4)):
        raise ValueError("invalid VST3 class")
    module = module or (FX_MODULE if effect else MODULE)
    name = FX_NAME if effect else NAME
    cid = FX_CID if effect else CID
    selected = fields[52] if not legacy else bytes(16)
    raw = str(target).encode()
    preset = b"FLRW\x02"+u32(len(raw))+u32(len(component_state))+bytes([any(selected)])+selected+raw+component_state
    params = struct.pack("<2097I",2096,*range(16),*range(65536,67616))
    state = u32(1)+chunk(1,u32(1)+bytes(60))+chunk(3,preset)+chunk(2,b"")+chunk(4,params)
    binary = module/"Contents/x86_64-win"/module.name
    fields.update({52:cid,54:name.encode(),55:str(binary).encode(),56:name.encode(),53:state})
    body = u32(8)+b"".join(chunk(k,v) for k,v in fields.items())
    out = prefix+b"\xd5"+varint(len(body))+body
    return out[:18]+u32(len(out)-22)+out[22:]

def replace(path, before, after):
    atomic_write(path, after, before=before)


def plan(root, backups, name, restore=False):
    matches = [p for p in root.rglob("*.fst") if p.stem == name]
    if len(matches) != 1:
        raise ValueError(f"missing or ambiguous: {name}")
    return plan_path(root, backups, matches[0], restore)


def plan_path(root, backups, path, restore=False):
    name = path.stem
    if path.resolve() != path.absolute():
        raise ValueError("linked favourite")
    backup = backups/path.relative_to(root)
    if backup.resolve() != backup.absolute():
        raise ValueError('linked backup')
    current = path.read_bytes()
    original = backup.read_bytes() if backup.exists() or restore else current
    source, fields, v2 = normalized(original, root, path, current)
    kind = fields.get(50,b"")[:4]
    if root.name in ("Generators","Effects") and kind != u32(7 if root.name == "Effects" else 8):
        raise ValueError("wrong menu type")
    generated = bridge(source, vst2=v2, require_target=not restore, label=name+" (Rust)")
    if current not in (original, generated, bridge(source, vst2=v2, require_target=False, legacy=True)):
        raise ValueError(f"favourite modified externally: {path}")
    return path, backup, original, current, original if restore else generated


def apply(plans):
    changed = []
    try:
        for path, backup, original, current, desired in plans:
            if current == desired:
                continue
            if not backup.exists():
                backup.parent.mkdir(parents=True, exist_ok=True)
                atomic_write(backup, original, create=True)
            if backup.read_bytes() != original:
                raise ValueError(f"backup mismatch: {backup}")
            replace(path, current, desired)
            changed.append((path, desired, current))
            if path.read_bytes() != desired:
                raise ValueError(f"failed verification: {path}")
    except Exception:
        for item in reversed(changed):
            replace(*item)
        raise


def install_module(module=MODULE):
    import shutil
    source = Path(__file__).resolve().parents[1]/"dist"/module.name
    if not all((source/"Contents/x86_64-win"/name).is_file() for name in ("fl-wrapper-worker.exe", "fl-wrapper-worker-x86.exe")):
        raise ValueError("build first")
    files = [(p, module/p.relative_to(source)) for p in source.rglob("*") if p.is_file()]
    for src, dst in files:
        if dst.resolve() != dst.absolute() or (dst.exists() and dst.read_bytes()!=src.read_bytes()):
            raise ValueError(f"different installed bundle: {module}")
    for src, dst in files:
        if not dst.exists():
            dst.parent.mkdir(parents=True,exist_ok=True)
            with src.open("rb") as reader, dst.open("xb") as writer:
                shutil.copyfileobj(reader,writer)
        if dst.read_bytes()!=src.read_bytes():
            raise ValueError(f"failed verification: {dst}")


def register(root):
    name, module = (FX_NAME, FX_MODULE) if root.name == "Effects" else (NAME, MODULE)
    effect = root.name == "Effects"
    kind = 7 if effect else 8
    path = root.parent/"Installed"/root.name/"VST3"/(name+".fst")
    binary = module/"Contents/x86_64-win"/module.name
    prefix = bytes.fromhex("464c686406000000300002003000464c64747d010000c70731312e352e35001c01c91e460072007500690074007900200057007200610070007000650072000000d43400000000000000000200000000000000100000000000000000000000000000000000000000000000000000000000000000000000cb2046004c0020005200750073007400200057007200610070007000650072000000")
    if effect:
        prefix = prefix.replace(title_event("FL Rust Wrapper"),title_event(name))
        prefix = prefix.replace(b"\xd4\x34"+bytes(8)+u32(2)+bytes(4)+u32(16), b"\xd4\x34"+bytes(8)+u32(2)+bytes(8))
    fields = {2:bytes.fromhex("00ffffffffffffffff087d5000000000000100000000000000"),50:u32(kind)+bytes(12),
              52:bytes(16),54:name.encode(),55:str(binary).encode()}
    body = u32(8)+b"".join(chunk(k,v) for k,v in fields.items())
    data = prefix+bytes([213])+varint(len(body))+body
    data = data[:18]+u32(len(data)-22)+data[22:]
    if not path.exists():
        path.parent.mkdir(parents=True,exist_ok=True)
        atomic_write(path, data, create=True)
    if path.read_bytes() != data:
        raise ValueError(f"existing FL index differs: {path}")

    from datetime import datetime
    stamp = datetime.fromtimestamp(binary.stat().st_mtime)
    days = (stamp-datetime(1899,12,30)).total_seconds()/86400
    date, = struct.unpack("<Q",struct.pack("<d",days))
    section = rf"[{root.name}\VST3\{name}]"
    meta = "\r\n".join([
        "fileversion=2", "ps_name="+name,
        rf"ps_presetfilename=%FLPluginDBPath%\Installed\{root.name}\VST3\{name}.fst",
        "ps_files=1", "ps_file_name_0="+name, "ps_file_filename_0="+str(binary),
        f"ps_file_plugclass_0={kind}","ps_file_bitsize_0=64","ps_file_arch_0=Intel",
        f"ps_file_date_0={date}",f"ps_file_size_0={binary.stat().st_size}",
        "ps_file_scanflags_0=1",""])
    index = root.parent/"Installed/.Plugins.ini"
    old = index.read_bytes()
    text = old.decode("utf-8-sig")
    nfo = path.with_suffix(".nfo")
    if not nfo.exists():
        atomic_write(nfo, meta.encode("utf-8-sig"), create=True, hidden=True)
    if "ps_file_filename_0="+str(binary) not in nfo.read_text("utf-8-sig").splitlines():
        raise ValueError("foreign metadata")
    if section.lower() in text.lower().splitlines():
        if "ps_file_filename_0="+str(binary) not in text.splitlines():
            raise ValueError("foreign FL database entry")
        return
    saved = Path(os.environ["LOCALAPPDATA"])/"FLWrapperTest/menu-originals"/("Plugins-before-effect.ini" if effect else "Plugins-original.ini")
    saved.parent.mkdir(parents=True,exist_ok=True)
    if not saved.exists():
        atomic_write(saved, old, create=True)
    if saved.read_bytes() != old:
        raise ValueError("FL database backup differs")
    extra = ("\r\n"+section+"\r\n"+meta).encode()
    replace(index, old, old + extra)
    if index.read_bytes() != old + extra:
        raise ValueError("FL database verification failed")


def intact(module):
    directory = module/"Contents/x86_64-win"
    return all((directory/file).is_file() and (directory/file).stat().st_size
               for file in (module.name, "fl-wrapper-worker.exe", "fl-wrapper-worker-x86.exe"))


def recovery(db, backups, native=False, modules=(MODULE,FX_MODULE), conflicts=None):
    plans = []
    for kind, module in zip(("Generators","Effects"), modules):
        if not native and intact(module):
            continue
        folder = backups if kind == "Generators" else backups/"Effects"
        for backup in folder.rglob("*.fst"):
            if kind == "Generators" and backup.is_relative_to(backups/"Effects"):
                continue
            root = db/kind
            path = root/backup.relative_to(folder)
            if not path.is_file() or path.read_bytes() == backup.read_bytes():
                continue
            try:
                entry = plan_path(root, folder, path, True)
                if entry[1] != backup:
                    raise ValueError(f"moved favourite: {path}")
            except ValueError:
                if conflicts is None:
                    raise
                conflicts.append(path)
                continue
            plans.append(entry)
    return plans


def bulk(db, backups, new_only=False):
    """Plan both menus without loading third-party code or touching Installed."""
    entries = []
    skipped = {}
    for kind in ("Generators", "Effects"):
        root = db/kind
        folder = backups if kind == "Generators" else backups/kind
        for path in sorted(root.rglob("*.fst")):
            try:
                if kind == "Generators" and path.relative_to(root).parts[0].lower()=="effects":
                    raise ValueError("reserved backup path")
                backup = folder/path.relative_to(root)
                if new_only and backup.exists():
                    continue
                # An upgrade must undo only our own exact generated preset.
                # Validate it against its backup even if the target was removed.
                if backup.is_file() and parse(backup.read_bytes())[1].get(52) in NATIVE_EDITOR_IDS:
                    restore = plan_path(root, folder, path, restore=True)
                    if restore[3] != restore[4]:
                        entries.append(restore)
                    skipped[path] = "Use FL's original route for this class"
                    continue
                entry = plan_path(root, folder, path)
                _, fields, v2 = normalized(entry[2], root, path, entry[3])
                if (not v2 and not any(fields[52])) or fields[52] in (CID, FX_CID):
                    raise ValueError("invalid class")
                if not v2 and fields[52] in NATIVE_EDITOR_IDS:
                    raise ValueError("Use FL's original route for this class")
                target = Path(fields[55].decode())
                if target.is_dir():
                    target = target/"Contents/x86_64-win"/target.name
                if target.resolve() in (m.resolve()/"Contents/x86_64-win"/m.name for m in (MODULE,FX_MODULE)):
                    raise ValueError("recursive wrapper")
                with target.open("rb") as binary:
                    if binary.read(2)!=b"MZ":
                        raise ValueError("invalid DOS signature")
                    binary.seek(60)
                    binary.seek(int.from_bytes(binary.read(4),"little"))
                    signature = binary.read(6)
                    if signature == bytes.fromhex("504500004c01"):
                        module = MODULE if kind == "Generators" else FX_MODULE
                        if not (module/"Contents/x86_64-win"/"fl-wrapper-worker-x86.exe").is_file():
                            raise ValueError("missing x86 worker")
                    elif signature != bytes.fromhex("504500006486"):
                        raise ValueError("unsupported PE machine")
                entries.append(entry)
            except (OSError,ValueError) as error:
                skipped[path] = str(error)
    return entries, skipped


def auto_plans(db, backups, modules=(MODULE,FX_MODULE)):
    # Only first-time additions. An explicit restore remains native.
    enabled = {db/k for k,m in zip(("Generators","Effects"),modules) if intact(m)}
    entries, _ = bulk(db, backups, new_only=True)
    plans = [e for e in entries if any(e[0].is_relative_to(root) for root in enabled)]
    for kind in ("Generators","Effects"):
        root = db/kind
        if root in enabled:
            continue
        folder = backups if kind=="Generators" else backups/kind
        for path in root.rglob("*.fst"):
            backup = folder/path.relative_to(root)
            if not backup.is_file():
                continue
            try:
                entry = plan_path(root,folder,path,True)
            except (OSError,ValueError):
                continue  # Another editor owns this favourite.
            if entry[3]!=entry[4]:
                plans.append(entry)
    return plans


def main(argv=None):
    import argparse
    import subprocess
    import winreg
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["list","preview","install-all","install","restore","native","repair","start"])
    parser.add_argument("names", nargs="*")
    parser.add_argument("--effects",action="store_true")
    args = parser.parse_args(argv)
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Image-Line\Shared\Paths") as key:
        data = Path(winreg.QueryValueEx(key,"Shared data")[0])
    root = data/"FL Studio/Presets/Plugin database"/("Effects" if args.effects else "Generators")
    backups = Path(os.environ["LOCALAPPDATA"])/"FLWrapperTest/menu-originals"
    if args.effects:
        backups = backups/"Effects"
    if args.action == "list":
        for path in root.rglob("*.fst"):
            try:
                entry = plan(root, backups, path.stem)
                print("active" if entry[3] == entry[4] else "candidate", path.stem)
            except ValueError:
                continue
        return
    if args.action == "install" and not args.names and not args.effects:
        args.action = "install-all"
    global_action = args.action in ("native","repair","start","install-all","preview")
    if global_action and (args.names or args.effects):
        parser.error("this action covers both menus")
    if not global_action and (not args.names or len(set(args.names)) != len(args.names)):
        parser.error("specify distinct favourite names")
    if data != Path.home()/"Documents/Image-Line":
        parser.error("unexpected FL profile")
    tasks = subprocess.check_output(["tasklist.exe","/fo","csv","/nh"],
        creationflags=subprocess.CREATE_NO_WINDOW, timeout=10).lower()
    if any(b'"'+exe+b'",' in tasks for exe in (b"fl.exe", b"fl64.exe")):
        parser.error("close FL Studio first")
    if args.action in ("install-all","preview"):
        plans, skipped = bulk(root.parent, backups)
        for kind in ("Generators","Effects"):
            subset = [e for e in plans if e[0].is_relative_to(root.parent/kind)]
            print(kind, "eligible", len(subset), "changes", sum(e[3]!=e[4] for e in subset))
        print("Skipped", len(skipped))
        if args.action == "preview":
            return
        for module, kind in ((MODULE,"Generators"),(FX_MODULE,"Effects")):
            install_module(module)
            register(root.parent/kind)
    elif global_action:
        plans = recovery(root.parent, backups, args.action == "native")
    else:
        plans = [plan(root, backups, n, args.action == "restore") for n in args.names]
    if args.action == "install":
        install_module(FX_MODULE if args.effects else MODULE)
        register(root)
    apply(plans)
    if args.action == "start":
        os.startfile(r"C:\Program Files\Image-Line\FL Studio 2026\FL64.exe")
    if args.action == "install-all":
        return
    for path, backup, *_ in plans:
        print(args.action, path, "original", backup)


if __name__ == "__main__":
    main()

