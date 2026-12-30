"""Staged bundle replacement with a verified backup and rollback."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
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
                path.write_bytes(data)
        if conflicts:
            raise RuntimeError("Files changed during installation; preserved: " + ", ".join(conflicts))


@contextmanager
def install_bundle(source, destination, backup):
    """Replace a bundle for the duration of a larger installation transaction."""
    source, destination, backup = map(Path, (source, destination, backup))
    expected = bundle_manifest(source)
    if destination.exists():
        original = bundle_manifest(destination)
        if backup.exists():
            raise ValueError(f"Backup already exists: {backup}")
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(destination, backup)
        if bundle_manifest(backup) != original:
            raise ValueError(f"Backup verification failed: {backup}")
    else:
        original = None
    destination.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix="fl-rust-stage-", dir=destination.parent))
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
