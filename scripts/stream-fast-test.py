"""Opt-in local FL lab. Restores the installed wrapper and FL profile on exit."""
import argparse
import array
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import time
import wave
import winreg
import xml.etree.ElementTree as ET


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def idle():
    listing = subprocess.check_output(
        ["tasklist.exe", "/fo", "csv", "/nh"],
        creationflags=subprocess.CREATE_NO_WINDOW, timeout=10)
    if b'"fl64.exe"' in listing.lower() or b'"fl.exe"' in listing.lower():
        raise RuntimeError("FL Studio is running")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", action="store_true", help="temporarily replace the verified lab wrapper")
    parser.add_argument("--settle-study", action="store_true", help="compare experimental Kontakt quiet periods")
    parser.add_argument("--prepare-study", action="store_true", help="compare early offline preparation")
    parser.add_argument("--profile", required=True, type=Path)
    parser.add_argument("--projects", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if not args.run:
        parser.error("--run is required")
    idle()
    local = Path(os.environ["LOCALAPPDATA"])
    installed = local / "Programs/Common/VST3/FL Rust Wrapper.vst3/Contents/x86_64-win/FL Rust Wrapper.vst3"
    original = Path("dist/FL Rust Wrapper.vst3/Contents/x86_64-win/FL Rust Wrapper.vst3")
    candidate = Path("target/release/fl_wrapper.dll")
    exe = Path("C:/Program Files/Image-Line/FL Studio 2026/FL64.exe")
    if digest(installed) != digest(original):
        raise RuntimeError("Installed wrapper differs from the verified original")
    for path in (candidate, exe, args.projects / "fl-kontakt-native-baseline.flp",
                 args.projects / "fl-kontakt-state-test.flp",
                 args.profile / "FL Studio/Presets/Plugin database/Installed/.Plugins.ini"):
        if not path.is_file():
            raise FileNotFoundError(path)
    args.output.mkdir(parents=True, exist_ok=False)
    backup = args.output / "wrapper-original.vst3"
    shutil.copy2(installed, backup)
    vst_root = installed.parents[3]
    fixtures = [Path("target/offline-fixtures") / name for name in
                ("FL Wrapper Test.vst3", "FL Wrapper Test Effect.vst3")]
    for fixture in fixtures:
        if not fixture.is_dir() or (vst_root / fixture.name).exists():
            raise RuntimeError(f"Fixture unavailable or already installed: {fixture.name}")
    staged = []
    report = ET.Element("stream-fast", os_cache="uncontrolled", experimental="true",
                        timing="WAV creation to last modification; includes plugin readiness")
    reference = None
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Image-Line\Shared\Paths",
                        0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
        previous, kind = winreg.QueryValueEx(key, "Shared data")
        if Path(previous) != Path.home() / "Documents/Image-Line":
            raise RuntimeError("Unexpected FL shared data")
        temporary = str(args.profile.resolve()) + "\\"
        try:
            for fixture in fixtures:
                destination = vst_root / fixture.name
                staged.append(destination)
                shutil.copytree(fixture, destination)
            shutil.copyfile(candidate, installed)
            winreg.SetValueEx(key, "Shared data", 0, kind, temporary)
            if args.prepare_study:
                modes = ("native", "fast25", "prep25", "prep25", "fast25", "native", "prep25")
            elif args.settle_study:
                modes = ("native", "fast300", "fast50", "fast25", "native", "fast25", "fast50", "fast25")
            else:
                modes = ("native", "slow", "fast", "fast", "native", "slow", "fast", "slow")
            for i, mode in enumerate(modes):
                idle()
                folder = args.output / str(i)
                folder.mkdir()
                name = "fl-kontakt-native-baseline" if mode == "native" else "fl-kontakt-state-test"
                wav = folder / (name + ".wav")
                trace = folder / "trace.log"
                env = dict(os.environ, FL_WRAPPER_TRACE=str(trace.resolve()),
                           FL_WRAPPER_FAST_OFFLINE="1",
                           FL_WRAPPER_PREPARE_OFFLINE="1" if mode.startswith("prep") else "0",
                           FL_WRAPPER_STREAM_FAST="1" if mode.startswith(("fast", "prep")) else "0",
                           FL_WRAPPER_SETTLE_MS=mode[4:] if mode.startswith(("fast", "prep")) and mode != "fast" else "300")
                start = time.perf_counter()
                proc = subprocess.Popen([exe, "/R", "/Ewav", "/O" + str(folder.resolve()),
                                         args.projects.resolve() / (name + ".flp")],
                                        env=env, creationflags=subprocess.CREATE_NO_WINDOW)
                try:
                    proc.wait(timeout=90)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                    raise
                elapsed = time.perf_counter() - start
                if proc.returncode or not wav.is_file():
                    raise RuntimeError(f"Export failed: {mode}, {proc.returncode}")
                stat = wav.stat()
                with wave.open(str(wav)) as audio:
                    geometry = (audio.getnchannels(), audio.getframerate(), audio.getsampwidth(), audio.getnframes())
                    data = audio.readframes(audio.getnframes())
                if geometry != (2, 44100, 2, 75797):
                    raise ValueError(geometry)
                samples = array.array("h", data)
                if reference is None:
                    reference = samples
                error = max(abs(a - b) for a, b in zip(samples, reference, strict=True))
                log = trace.read_text() if trace.exists() else ""
                import re
                waits = re.findall(r"offline_ready wait_ms=(\d+) fast=(\w+)", log)
                row = ET.SubElement(report, "run", mode=mode, index=str(i),
                                    total_s=f"{elapsed:.3f}",
                                    wav_s=f"{stat.st_mtime - stat.st_birthtime:.3f}",
                                    max_lsb=str(error), sha256=hashlib.sha256(data).hexdigest(),
                                    ready=str(waits), failed=str("offline_failed" in log))
                ET.indent(report)
                ET.ElementTree(report).write(args.output / "results.xml", encoding="utf-8", xml_declaration=True)
                print(row.attrib, flush=True)
                if error > 1 or "offline_failed" in log:
                    raise RuntimeError(f"Audio or offline processing failed: {mode}, max LSB {error}")
                if mode != "native" and not waits:
                    raise RuntimeError(f"Missing offline readiness confirmation: {mode}")
        finally:
            # Backup remains on disk for recovery if the process is interrupted.
            try:
                if winreg.QueryValueEx(key, "Shared data")[0] == temporary:
                    winreg.SetValueEx(key, "Shared data", 0, kind, previous)
            finally:
                try:
                    shutil.copy2(backup, installed)
                finally:
                    for destination in staged:
                        if destination.parent.resolve() != vst_root.resolve():
                            raise RuntimeError("Unexpected fixture path")
                        if destination.exists():
                            shutil.move(str(destination), str(args.output.resolve() / destination.name))


if __name__ == "__main__":
    main()
