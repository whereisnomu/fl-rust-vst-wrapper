"""Render a disposable FL project using the registered wrapper class and a local build.

This does not replace the installed wrapper. Enumerating the live FL process's
modules distinguishes a local build from the registered installed one.
"""
import argparse
import hashlib
import importlib.util
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import shutil
import subprocess
import time
import wave
import winreg

from check_fl_session import running

ROOT = Path(__file__).resolve().parents[1]
OUT = None


def verify_control(binary, observed_modules, wav, trace, expected_tail):
    """Reject an apparently successful export that tested the wrong route."""
    if str(binary.resolve()).lower() not in {p.lower() for p in observed_modules}:
        raise RuntimeError("FL did not load the requested local wrapper")
    if not wav.is_file():
        raise RuntimeError("FL returned without the expected WAV")
    with wave.open(str(wav), "rb") as audio:
        if (audio.getnchannels(), audio.getframerate(), audio.getsampwidth()) != (2, 44100, 2):
            raise RuntimeError("Unexpected WAV format")
        pcm = audio.readframes(audio.getnframes())
    if not pcm or not any(pcm):
        raise RuntimeError("FL exported silence")
    if not trace.is_file():
        raise RuntimeError("Missing fixture trace")
    expected = f"module=FL Wrapper Test instance="
    phase = f"phase=tail_samples_{expected_tail}"
    lines = trace.read_text(encoding="utf-8").splitlines()
    if not any(expected in line and line.endswith(phase) for line in lines):
        raise RuntimeError("Worker did not query the expected fixture tail")


def module_paths(pid):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    psapi.EnumProcessModulesEx.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.HMODULE),
                                          wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.DWORD]
    psapi.GetModuleFileNameExW.argtypes = [wintypes.HANDLE, wintypes.HMODULE,
                                          wintypes.LPWSTR, wintypes.DWORD]
    handle = kernel.OpenProcess(0x0400 | 0x0010, False, pid)
    if not handle:
        return []
    try:
        modules = (wintypes.HMODULE * 2048)()
        size = wintypes.DWORD()
        if not psapi.EnumProcessModulesEx(handle, modules, ctypes.sizeof(modules), ctypes.byref(size), 3):
            return []
        result = []
        for module in modules[:min(size.value // ctypes.sizeof(wintypes.HMODULE), len(modules))]:
            name = ctypes.create_unicode_buffer(32768)
            if psapi.GetModuleFileNameExW(handle, module, name, len(name)):
                result.append(name.value)
        return result
    finally:
        kernel.CloseHandle(handle)


def main():
    global OUT
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="New test directory inside target")
    parser.add_argument("--redirect-index", action="store_true",
                        help="Redirect the registered wrapper only in the copied FL profile")
    parser.add_argument("--tail-samples", type=int, default=8192,
                        help="Tail reported by the fixture, in samples")
    parser.add_argument("--echo-frames", type=int, default=8192,
                        help="Fixture echo delay in frames (0 to 8192)")
    args = parser.parse_args()
    if not 0 <= args.tail_samples <= 8192 or not 0 <= args.echo_frames <= 8192:
        parser.error("Tail and echo must be between 0 and 8192 samples")
    OUT = args.output.resolve()
    if not OUT.is_relative_to((ROOT / "target").resolve()) or OUT == (ROOT / "target").resolve():
        parser.error("Output must be a new directory inside target")
    if running():
        raise RuntimeError("Another FL or worker is running")
    spec = importlib.util.spec_from_file_location("tail_lab", ROOT / "scripts/tail-fl-lab.py")
    lab = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lab)
    OUT.mkdir()
    profile = OUT / "userdata"
    shutil.copytree(lab.SOURCE, profile)
    fixture_root = OUT / "fixture"
    fixture_root.mkdir()
    shutil.copytree(ROOT / "target/tail-fl-lab/FL Wrapper Test.vst3",
                    fixture_root / "FL Wrapper Test.vst3")
    module = OUT / "FL Rust Wrapper.vst3"
    binary_dir = module / "Contents/x86_64-win"
    binary_dir.mkdir(parents=True)
    binary = binary_dir / module.name
    shutil.copy2(ROOT / "target/release/fl_wrapper.dll", binary)
    shutil.copy2(ROOT / "target/release/fl-wrapper-worker.exe", binary_dir)
    digest = hashlib.sha256(binary.read_bytes()).hexdigest()
    if args.redirect_index:
        database = profile / "FL Studio/Presets/Plugin database/Installed"
        fst = database / "Generators/VST3/FL Rust Wrapper.fst"
        prefix, fields = lab.menu_bridge.parse(fst.read_bytes())
        old_path = fields[55]
        fields[55] = str(binary).encode("utf-8")
        body = lab.menu_bridge.u32(8) + b"".join(lab.menu_bridge.chunk(k, v) for k, v in fields.items())
        patched = prefix + b"\xd5" + lab.menu_bridge.varint(len(body)) + body
        fst.write_bytes(patched[:18] + lab.menu_bridge.u32(len(patched) - 22) + patched[22:])
        # Windows refuses truncating some hidden files even when writable.
        # Only the disposable copy is changed, and its attributes are restored.
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetFileAttributesW.argtypes = [wintypes.LPCWSTR]
        kernel.GetFileAttributesW.restype = wintypes.DWORD
        kernel.SetFileAttributesW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
        for index in (database / ".Plugins.ini", fst.with_suffix(".nfo")):
            contents = index.read_bytes()
            if contents.count(old_path) != 1:
                raise RuntimeError(f"Unexpected copied database entry: {index}")
            attrs = kernel.GetFileAttributesW(str(index))
            if attrs == 0xFFFFFFFF or not kernel.SetFileAttributesW(str(index), attrs & ~3):
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                index.write_bytes(contents.replace(old_path, fields[55]))
            finally:
                if not kernel.SetFileAttributesW(str(index), attrs):
                    raise ctypes.WinError(ctypes.get_last_error())
    lab.plugin_root = lambda: fixture_root
    production_cid = lab.menu_bridge.CID
    bridge = lab.menu_bridge.bridge

    def production_bridge(data, **kwargs):
        lab.menu_bridge.NAME = "FL Rust Wrapper"
        lab.menu_bridge.CID = production_cid
        kwargs["module"] = module
        return bridge(data, **kwargs)

    lab.menu_bridge.bridge = production_bridge
    project = OUT / "control.flp"
    project.write_bytes(lab.project())
    project_digest = hashlib.sha256(project.read_bytes()).hexdigest()
    output = OUT / "render"
    output.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("FL_WRAPPER_", "FL_FIXTURE_"))}
    env.update(LOCALAPPDATA=str(OUT / "localappdata"), FL_FIXTURE_TAIL=str(args.tail_samples),
               FL_FIXTURE_ECHO_FRAMES=str(args.echo_frames), FL_WRAPPER_LIFECYCLE_TRACE=str(OUT / "trace.log"),
               FL_WRAPPER_TRACE=str(OUT / "engine.log"))
    observed_modules = set()
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, lab.KEY, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
        original, kind = winreg.QueryValueEx(key, "Shared data")
        temporary = str(profile) + "\\"
        if running():
            raise RuntimeError("FL started independently")
        try:
            winreg.SetValueEx(key, "Shared data", 0, kind, temporary)
            with subprocess.Popen([lab.FL, "/R", "/Ewav", "/O" + str(output), project], env=env,
                                  creationflags=subprocess.CREATE_NO_WINDOW) as proc:
                deadline = time.monotonic() + 80
                try:
                    while proc.poll() is None:
                        observed_modules.update(p for p in module_paths(proc.pid)
                                                if p.lower().endswith(".vst3"))
                        if time.monotonic() >= deadline:
                            raise TimeoutError("Control render timed out")
                        time.sleep(.1)
                    code = proc.returncode
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait(timeout=10)
                if code:
                    raise RuntimeError(f"FL exited {code}")
        finally:
            current, _ = winreg.QueryValueEx(key, "Shared data")
            if current != temporary:
                raise RuntimeError("Shared data changed independently; not restoring over it")
            winreg.SetValueEx(key, "Shared data", 0, kind, original)
    if hashlib.sha256(project.read_bytes()).hexdigest() != project_digest:
        raise RuntimeError("Test project changed")
    trace = OUT / "trace.log"
    verify_control(binary, observed_modules, output / "control.wav", trace, args.tail_samples)
    print(f"local_wrapper_sha256={digest}")
    print("observed_modules:", sorted(observed_modules))
    print(f"local_wrapper_observed={str(binary.resolve()).lower() in {p.lower() for p in observed_modules}}")
    print(f"wav_exists={(output / 'control.wav').is_file()}")
    print("tail_events:")
    if trace.exists():
        print("\n".join(line for line in trace.read_text(encoding="utf-8").splitlines()
                        if "tail_samples_" in line))


if __name__ == "__main__":
    main()
