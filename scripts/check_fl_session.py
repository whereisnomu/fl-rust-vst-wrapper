"""Opt-in local test. Use trusted disposable FLPs that export unattended."""
import argparse
import ctypes
import hashlib
import os
from pathlib import Path
import re
import subprocess as sp
import time
import wave
import xml.etree.ElementTree as ET


def running():
    data = sp.check_output(["tasklist.exe", "/fo", "csv", "/nh"],
                           creationflags=sp.CREATE_NO_WINDOW, timeout=10)
    names = {line.split(b'",', 1)[0].lower().lstrip(b'"') for line in data.splitlines()}
    return names.intersection({b"fl64.exe", b"fl.exe", b"fl-wrapper-worker.exe",
                               b"fl-wrapper-worker-x86.exe", b"fl-rust-wrapper-setup.exe"})


def session_exists(pid):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenMutexW.restype = ctypes.c_void_p
    kernel.OpenMutexW.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.OpenMutexW(0x00100000, False, rf"Local\FLRustMenuSession-{pid}")
    if not handle:
        error = ctypes.get_last_error()
        if error != 2:
            raise ctypes.WinError(error)
        return False
    kernel.CloseHandle(handle)
    return True


def stamp(path):
    try:
        return path.stat().st_mtime_ns
    except FileNotFoundError:
        return None


def verify(wrapped, observed, early, changed, remaining, loaded, *, expect_load_failure=False):
    if early:
        raise ValueError("Menu sync during FL session")
    if remaining:
        raise ValueError("Leftover processes")
    if expect_load_failure and not wrapped:
        raise ValueError("A stock export cannot exercise wrapper load failure")
    if observed != wrapped or loaded != (wrapped and not expect_load_failure):
        raise ValueError("Unexpected session helper or plugin load")
    if changed != wrapped:
        raise ValueError("Unexpected sync after FL exit")


def verify_faults(faults, pid, *, expected=None):
    """A healthy slot can hide a failed one in an otherwise valid PCM mix."""
    for row in faults:
        if (row.tag != "export_failure" or row.get("pid") != str(pid)
                or not re.fullmatch("[0-9a-f]{16}", row.get("instance", ""))
                or not re.fullmatch(r'[^/\\:]+', row.get("plugin", ""))
                or any(not re.fullmatch("[1-9][0-9]*", row.get(k, "")) for k in ("attempt", "revision"))
                or not re.fullmatch("[0-9]+", row.get("frame", ""))
                or row.get("error") not in {"load_failed", "timeout", "process_failed", "incomplete"}):
            raise ValueError("Invalid or unrelated export report")
    if expected is not None and len(faults) == 1 and faults[0].get("error") == expected:
        return
    if faults:
        raise ValueError("Unexpected export failure " + ", ".join(
            f"{r.get('plugin')} [{r.get('instance')}] {r.get('error')} at {r.get('frame')}"
            for r in faults))
    if expected is not None:
        raise ValueError(f"Missing export failure {expected}")


def audio_summary(source, *, allow_silence=False):
    digest = hashlib.sha256()
    with wave.open(source, "rb") as wav:
        frames = wav.getnframes()
        width = wav.getsampwidth()
        channels = wav.getnchannels()
        rate = wav.getframerate()
        silent = b"\x80" if width == 1 else b"\0"
        size = 0
        signal = False
        while data := wav.readframes(65536):
            size += len(data)
            digest.update(data)
            signal |= data != silent * len(data)
    if not frames or size != frames * width * channels:
        raise ValueError("Empty or truncated export")
    if not signal and not allow_silence:
        raise ValueError("Silent export")
    return dict(frames=str(frames), width=str(width), channels=str(channels),
                rate=str(rate), pcm_sha256=digest.hexdigest())


def run(exe, project, dest, marker, wrapped, *, allow_silence=False, expected_fault=None):
    expect_load_failure = expected_fault is not None
    if running():
        raise RuntimeError("Close FL Studio and finish wrapper tests first")
    original = hashlib.sha256(project.read_bytes()).digest()
    folder = dest / ("wrapped" if wrapped else "stock")
    folder.mkdir()
    trace = folder / "trace.log"
    before = stamp(marker)
    observed = early = False
    reports = folder.resolve() / "export-faults"
    env = dict(os.environ, FL_WRAPPER_TRACE=str(trace), FL_WRAPPER_REPORT_DIR=str(reports))
    with sp.Popen([exe, "/R", "/Ewav", "/O" + str(folder), project],
                  creationflags=sp.CREATE_NO_WINDOW, env=env) as proc:
        try:
            deadline = time.monotonic() + 100
            while proc.poll() is None:
                observed |= session_exists(proc.pid)
                early |= stamp(marker) != before and proc.poll() is None
                if time.monotonic() > deadline:
                    raise TimeoutError("Test export did not finish")
                time.sleep(.05)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)
    if proc.returncode:
        raise RuntimeError(f"FL exit {proc.returncode}")
    start = time.monotonic()
    while True:
        remaining = running()
        if time.monotonic() - start > 35:
            break
        if not remaining and time.monotonic() - start >= 2 and (not wrapped or stamp(marker) != before):
            break
        time.sleep(.3)
    events = trace.read_text(encoding="utf-8") if trace.exists() else ""
    faults = [ET.parse(p).getroot() for p in reports.glob("*.xml")]
    verify_faults(faults, proc.pid, expected=expected_fault)
    loaded = "load_ready pid=" in events
    if expect_load_failure and "load_failed " not in events:
        raise ValueError("No explicit worker load failure")
    changed = stamp(marker) != before
    verify(wrapped, observed, early, changed, remaining, loaded, expect_load_failure=expect_load_failure)
    if hashlib.sha256(project.read_bytes()).digest() != original:
        raise RuntimeError("Input changed")
    audio = audio_summary(str(folder / project.with_suffix(".wav").name), allow_silence=allow_silence)
    row = ET.Element("run", mode=folder.name, **audio, helper=str(observed),
                     sync_after_exit=str(changed), loaded=str(loaded), remaining="0")
    row.extend(faults)
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stock", type=Path)
    parser.add_argument("wrapped", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--fl", type=Path, default=Path("C:/Program Files/Image-Line/FL Studio 2026/FL64.exe"))
    args = parser.parse_args()
    app = Path(os.environ["LOCALAPPDATA"]) / "FLRustWrapper"
    runtime = Path((app / "active-runtime.txt").read_text(encoding="utf-8"))
    digest = hashlib.sha256(runtime.read_bytes()).hexdigest()
    if runtime != app / ("runtime-" + digest[:16]) / "FL-Rust-Wrapper-Setup.exe":
        parser.error("Unexpected installed runtime")
    output = args.output.resolve()
    projects = [p.resolve(strict=True) for p in (args.stock, args.wrapped)]
    if projects[0] == projects[1] or any(p.suffix.lower() != ".flp" for p in projects):
        parser.error("Supply two different test FLPs")
    output.mkdir()
    root = ET.Element("sessions", setup_sha256=digest)
    for project, wrapped in zip(projects, (False, True)):
        result = run(args.fl.resolve(strict=True), project, output, app / "last-sync.txt", wrapped)
        print(result.attrib, flush=True)
        root.append(result)
    ET.ElementTree(root).write(output / "session.xml", encoding="utf-8")


if __name__ == "__main__":
    main()
