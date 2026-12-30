"""Opt-in cache for repeat FL CLI exports. See docs/wav-cache.md."""
import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import time
import wave


def file_hash(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def indexed_hashes(files, index):
    # Opt-in: metadata can miss changes that preserve all recorded attributes.
    index = Path(index)
    index.parent.mkdir(parents=True, exist_ok=True)
    result = []
    with closing(sqlite3.connect(index, timeout=30)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS hashes (path TEXT PRIMARY KEY, stamp TEXT, digest TEXT)")
        for file in files:
            def stamp():
                s = file.stat()
                return json.dumps([s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns])
            before = stamp()
            row = db.execute("SELECT stamp, digest FROM hashes WHERE path = ?", (str(file),)).fetchone()
            digest = row[1] if row and row[0] == before else file_hash(file)
            if stamp() != before:
                raise RuntimeError(f"File changed during hashing: {file}")
            if not row or row[0] != before:
                db.execute("INSERT OR REPLACE INTO hashes VALUES (?, ?, ?)", (str(file), before, digest))
            result.append([str(file), digest])
    return result


def load_manifest(path, fl, index=None):
    path = Path(path).resolve()
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema") != 1 or data.get("allow_replay") is not True:
        raise ValueError("Manifest must explicitly allow replay with schema 1")
    if not isinstance(data.get("settings"), dict) or not data["settings"]:
        raise ValueError("Declare the FL render settings and environment")
    if not isinstance(data.get("dependencies"), list):
        raise ValueError("Declare all external dependencies, even if the list is empty")
    project = (path.parent / data["project"]).resolve()
    files = [project, Path(fl).resolve(), *((path.parent / p).resolve() for p in data["dependencies"])]
    if project.suffix.lower() != ".flp":
        raise ValueError("Expected an FLP project")
    files = sorted(set(files), key=lambda p: str(p).casefold())
    for file in files:
        if not file.is_file():
            raise FileNotFoundError(file)
    entries = indexed_hashes(files, index) if index else [[str(file), file_hash(file)] for file in files]
    identity = dict(schema=1, project=str(project), files=entries, settings=data["settings"])
    key = hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return key, project


def validate_wav(path):
    with wave.open(str(path), "rb") as audio:
        if audio.getnframes() <= 0 or audio.getnchannels() <= 0:
            raise ValueError("Empty WAV")
        expected = audio.getnframes() * audio.getnchannels() * audio.getsampwidth()
        size = 0
        for chunk in iter(lambda: audio.readframes(65536), b""):
            size += len(chunk)
        if size != expected:
            raise ValueError("Truncated WAV")


def store(cache, key, source):
    cache = Path(cache)
    cache.mkdir(parents=True, exist_ok=True)
    validate_wav(source)
    destination = cache / key
    with tempfile.TemporaryDirectory(prefix="entry-", dir=cache) as tmp:
        entry = Path(tmp) / "data"
        entry.mkdir()
        shutil.copyfile(source, entry / "audio.wav")
        metadata = dict(schema=1, sha256=file_hash(entry / "audio.wav"))
        (entry / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
        try:
            entry.rename(destination)
        except OSError:
            if not destination.is_dir():
                raise
    return destination


def restore(cache, key, output):
    entry = Path(cache) / key
    if not entry.exists():
        return False
    metadata = json.loads((entry / "metadata.json").read_text(encoding="utf-8"))
    source = entry / "audio.wav"
    if metadata.get("schema") != 1 or file_hash(source) != metadata.get("sha256"):
        raise ValueError("Corrupt cache entry")
    validate_wav(source)
    output = Path(output)
    # Exclusive creation protects existing user files.
    with output.open("xb") as target:
        try:
            with source.open("rb") as stream:
                shutil.copyfileobj(stream, target)
        except BaseException:
            target.close()
            output.unlink()
            raise
    return True


def render(manifest, fl, cache, output, timeout, trust_metadata=False):
    index = Path(cache) / "file-index.sqlite3" if trust_metadata else None
    key, project = load_manifest(manifest, fl, index)
    if restore(cache, key, output):
        return "hit"
    if Path(output).exists():
        raise FileExistsError(output)
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    if os.name != "nt":
        raise RuntimeError("FL Studio export requires Windows")
    listing = subprocess.check_output(["tasklist.exe", "/fo", "csv", "/nh"],
                                      creationflags=flags, timeout=10).lower()
    if b'"fl64.exe"' in listing or b'"fl.exe"' in listing:
        raise RuntimeError("Close FL Studio before a cache miss")
    Path(cache).mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="export-", dir=cache) as tmp:
        proc = subprocess.Popen([str(Path(fl).resolve()), "/R", "/Ewav", "/O" + str(Path(tmp).resolve()),
                                 str(project)], creationflags=flags)
        try:
            code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise
        if code:
            raise RuntimeError(f"FL exited with {code}")
        source = Path(tmp) / (project.stem + ".wav")
        validate_wav(source)
        if load_manifest(manifest, fl, index)[0] != key:
            raise RuntimeError("Dependencies changed during export")
        store(cache, key, source)
    if not restore(cache, key, output):
        raise RuntimeError("Cache entry missing after export")
    return "miss"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("render", "seed"))
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--fl", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--source", type=Path, help="Verified matching WAV for seed")
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--trust-file-metadata", action="store_true", help="reuse dependency hashes using file metadata")
    args = parser.parse_args()
    start = time.perf_counter()
    if args.action == "seed":
        if not args.source:
            parser.error("seed requires --source")
        index = args.cache / "file-index.sqlite3" if args.trust_file_metadata else None
        key, _ = load_manifest(args.manifest, args.fl, index)
        store(args.cache, key, args.source)
        result = "seeded"
    else:
        if not args.output:
            parser.error("render requires --output")
        result = render(args.manifest, args.fl, args.cache, args.output, args.timeout, args.trust_file_metadata)
    print(json.dumps(dict(result=result, seconds=round(time.perf_counter() - start, 6))))


if __name__ == "__main__":
    main()
