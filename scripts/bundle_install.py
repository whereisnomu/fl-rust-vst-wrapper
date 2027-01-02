"""Staged bundle replacement with a verified backup and rollback."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile


def bundle_manifest(root):
    root = Path(root)
    if not root.is_dir() or root.resolve() != root.absolute():
        raise ValueError(f"Invalid bundle directory: {root}")
    result = {}
    for path in root.rglob("*"):
        if path.resolve() != path.absolute():
            raise ValueError(f"Linked bundle entry: {path}")
        if path.is_file():
            with path.open("rb") as stream:
                result[path.relative_to(root).as_posix()] = hashlib.file_digest(
                    stream, "sha256"
                ).hexdigest()
    if not result:
        raise ValueError(f"Empty bundle: {root}")
    return result


def payload_manifest(root, names):
    return {name: bundle_manifest(Path(root) / name) for name in names}


def verify_payload(root, names):
    root = Path(root)
    declared = json.loads((root / "payload-manifest.json").read_text(encoding="utf-8"))
    actual = payload_manifest(root, names)
    if declared != actual:
        raise ValueError("Payload manifest mismatch")
    return actual


def atomic_write(path, data, *, before=None, create=False, hidden=False):
    """Flush in the same directory. Never expose a partial FL entry or backup."""
    path = Path(path)
    if path.resolve() != path.absolute():
        raise ValueError(f"Linked installation path: {path}")
    stream = tempfile.NamedTemporaryFile(dir=path.parent, prefix="flrw-", suffix=".tmp",
                                         delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if os.name == "nt":
            import ctypes
            attrs = 34 if hidden else 32
            if not create and path.exists():
                attrs = path.stat().st_file_attributes
                if attrs & 1:
                    raise PermissionError(f"Read-only file: {path}")
            # Only carry read-only, hidden, system and archive flags.
            if not ctypes.windll.kernel32.SetFileAttributesW(str(temp), attrs & 0x27 or 128):
                raise ctypes.WinError()
        if before is not None and path.read_bytes() != before:
            raise ValueError(f"changed during update: {path}")
        if not create:
            os.replace(temp, path)
        elif os.name == "nt":
            temp.rename(path)  # refuses to overwrite an existing destination
        else:
            os.link(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def begin_update(journal, backup, modules, payload):
    """Record known bundle contents before the first directory swap."""
    entries = {m.name: [bundle_manifest(m) if m.exists() else None,
                        bundle_manifest(payload / m.name)] for m in modules}
    atomic_write(journal, json.dumps({"backup": backup.name, "entries": entries}).encode(),
                 create=True)
    return entries


def recover_update(journal, modules):
    """Repair a rename gap on retry. Never replace a surviving or edited bundle."""
    if not journal.exists():
        return
    info = json.loads(FileChanges.read(journal))
    if (not re.fullmatch(r"backup-[0-9]{8}-[0-9]{6}", info["backup"])
            or set(info["entries"]) != {m.name for m in modules}):
        raise ValueError(f"Invalid installation journal: {journal}")
    backup = journal.parent / info["backup"]
    missing = []
    for module in modules:
        original, expected = info["entries"][module.name]
        if module.exists():
            if bundle_manifest(module) not in (original, expected):
                raise ValueError(f"Bundle changed after interruption: {module}")
        elif original is not None:
            source = backup / module.name
            if module.resolve() != module.absolute() or bundle_manifest(source) != original:
                raise ValueError(f"Cannot verify recovery copy: {source}")
            missing.append((module, source, original))
    for module, source, original in missing:
        with tempfile.TemporaryDirectory(dir=backup, prefix="fl-rust-stage-") as stage:
            candidate = Path(stage) / "original"
            shutil.copytree(source, candidate)
            if bundle_manifest(candidate) != original:
                raise ValueError(f"Recovery copy mismatch: {source}")
            candidate.rename(module)
    journal.unlink()


class FileChanges:
    """Roll back tracked files only while they still contain our last write."""
    def __init__(self):
        self.before = {}
        self.after = {}

    @staticmethod
    def read(path):
        if path.resolve() != path.absolute():
            raise ValueError(f"Linked installation path: {path}")
        return path.read_bytes() if path.exists() else None

    def run(self, paths, action):
        paths = tuple(map(Path, paths))
        for path in paths:
            data = self.read(path)
            self.before.setdefault(path, data)
        try:
            return action()
        finally:
            for path in paths:
                self.after[path] = self.read(path)

    def rollback(self):
        conflicts = []
        for path, data in reversed(tuple(self.before.items())):
            if self.read(path) != self.after.get(path):
                conflicts.append(str(path))
                continue
            if data is None:
                path.unlink(missing_ok=True)
            elif self.after.get(path) != data:
                path.parent.mkdir(parents=True, exist_ok=True)
                atomic_write(path, data, before=self.after.get(path))
        if conflicts:
            raise RuntimeError("Files changed during installation; preserved: " + ", ".join(conflicts))


@contextmanager
def install_bundle(source, destination, backup, recorded=None):
    """Replace a bundle for the duration of a larger installation transaction."""
    source, destination, backup = map(Path, (source, destination, backup))
    expected = bundle_manifest(source)
    original = bundle_manifest(destination) if destination.exists() else None
    if recorded is not None and recorded != [original, expected]:
        raise ValueError(f"Bundle changed during preparation: {destination}")
    if original is not None:
        if backup.exists():
            raise ValueError(f"Backup already exists: {backup}")
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(destination, backup)
        if bundle_manifest(backup) != original:
            raise ValueError(f"Backup verification failed: {backup}")
        if original == expected:
            yield
            return
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Keep interrupted staging trees out of the VST scanner's search path.
    backup.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix="fl-rust-stage-", dir=backup.parent))
    staged, displaced = stage / "new", stage / "original"
    moved = installed = False
    cleanup = True
    try:
        shutil.copytree(source, staged)
        if bundle_manifest(staged) != expected:
            raise ValueError("Staged bundle verification failed")
        if original is not None:
            if bundle_manifest(destination) != original:
                raise ValueError(f"Bundle changed before replacement: {destination}")
            os.replace(destination, displaced)
            moved = True
        os.replace(staged, destination)
        installed = True
        yield
    except BaseException:
        cleanup = False
        if installed:
            if not destination.exists() or bundle_manifest(destination) != expected:
                cleanup = False
                raise RuntimeError(f"Installed bundle changed; recovery files remain in {stage}")
            os.replace(destination, staged)
        if moved:
            if destination.exists():
                cleanup = False
                raise RuntimeError(f"Destination changed; recovery files remain in {stage}")
            try:
                os.replace(displaced, destination)
            except OSError:
                cleanup = False
                raise
        cleanup = True
        raise
    finally:
        if cleanup:
            try:
                shutil.rmtree(stage)
            except OSError:
                # The verified backup remains available if Windows holds a file open.
                pass
