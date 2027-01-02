"""Probe FL's tail queries with unique local VST3 identities and a disposable profile."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import time
import winreg

import menu_bridge
from check_fl_session import running
from drum_pair import DB, FL, LAB, make_project
from menu_bridge import chunk, parse, u32, varint


ROOT = Path(__file__).resolve().parents[1]
LABROOT = ROOT / "target/tail-fl-lab"
SOURCE = Path(os.environ["LOCALAPPDATA"]) / "FLWrapperTest/sessions/d43ce8cc23334b4491ba55d80ad45332/userdata"
KEY = r"Software\Image-Line\Shared\Paths"
# VST3 class IDs are COM-compatible TUID bytes on Windows; packing the
# source u32 words as little-endian does not produce the factory's IDs.
LAB_CID = bytes.fromhex("57524c4610540109a174824101000091")
FIXTURE_CID = bytes.fromhex("53544c4610540101a174824101000001")


def plugin_root():
    return LABROOT / "localappdata/Programs/Common/VST3"


def verify_factory_ids():
    """Reject stale fixtures before temporarily switching FL's profile."""
    probe = (ROOT / "target/release/fl-probe.exe").resolve(strict=True)
    for name, cid in (("FL Rust Wrapper Lab", LAB_CID), ("FL Wrapper Test", FIXTURE_CID)):
        bundle = (plugin_root() / (name + ".vst3")).resolve(strict=True)
        result = subprocess.run([probe, bundle, "--scan-list"], cwd=ROOT, text=True,
                                capture_output=True, timeout=20, check=True,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        expected = f"class={cid.hex()} name={name}"
        if result.stdout.splitlines() != [expected]:
            raise ValueError(f"Unexpected factory identity for {name}: {result.stdout!r}")


def project():
    raw = (DB / "Installed/Generators/VST3/D-50.fst").read_bytes()
    prefix, fields = parse(raw)
    fixture = plugin_root() / "FL Wrapper Test.vst3"
    wrapper = plugin_root() / "FL Rust Wrapper Lab.vst3"
    fields.update({52: FIXTURE_CID, 54: b"FL Wrapper Test", 55: str(fixture).encode(),
                   56: b"FL Wrapper Test"})
    body = u32(8) + b"".join(chunk(k, v) for k, v in fields.items())
    fav = prefix + b"\xd5" + varint(len(body)) + body
    fav = fav[:18] + u32(len(fav) - 22) + fav[22:]
    menu_bridge.NAME = "FL Rust Wrapper Lab"
    menu_bridge.CID = LAB_CID
    wrapped = menu_bridge.bridge(fav, module=wrapper)
    # FactoryInfo.vendor is shared by the test and production builds, while
    # bridge() normally assumes the production class name and vendor match.
    prefix, fields = parse(wrapped)
    fields[56] = b"FL Rust Wrapper"
    body = u32(8) + b"".join(chunk(k, v) for k, v in fields.items())
    wrapped = prefix + b"\xd5" + varint(len(body)) + body
    wrapped = wrapped[:18] + u32(len(wrapped) - 22) + wrapped[22:]
    return make_project(LAB.read_bytes(), wrapped, "Tail Lab")


def main():
    if running():
        raise RuntimeError("Close FL and finish other wrapper tests before running the lab")
    if not SOURCE.is_dir():
        raise FileNotFoundError(SOURCE)
    # Stage in the disposable LOCALAPPDATA VST3 location; never modify the
    # user's actual VST directory or overwrite a previous lab attempt.
    staged = plugin_root()
    staged.mkdir(parents=True, exist_ok=False)
    for name in ("FL Rust Wrapper Lab.vst3", "FL Wrapper Test.vst3"):
        shutil.copytree(ROOT / "target/tail-fl-lab" / name, staged / name)
    verify_factory_ids()
    profile = LABROOT / "userdata"
    if profile.exists():
        raise FileExistsError(profile)
    shutil.copytree(SOURCE, profile)
    flp = LABROOT / "tail.flp"
    with flp.open("xb") as stream:
        stream.write(project())
    before = hashlib.sha256(flp.read_bytes()).hexdigest()
    output = LABROOT / "render"
    output.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("FL_WRAPPER_", "FL_FIXTURE_"))}
    env.update(LOCALAPPDATA=str(LABROOT / "localappdata"), FL_FIXTURE_TAIL="8192",
               FL_FIXTURE_ECHO_FRAMES="8192", FL_WRAPPER_LIFECYCLE_TRACE=str(LABROOT / "trace.log"),
               FL_WRAPPER_TRACE=str(LABROOT / "engine.log"))
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, KEY, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
        original, kind = winreg.QueryValueEx(key, "Shared data")
        temporary = str(profile) + "\\"
        if running():
            raise RuntimeError("Another FL or worker started before profile switch")
        try:
            winreg.SetValueEx(key, "Shared data", 0, kind, temporary)
            with subprocess.Popen([FL, "/R", "/Ewav", "/O" + str(output), flp], env=env,
                                  creationflags=subprocess.CREATE_NO_WINDOW) as proc:
                try:
                    code = proc.wait(timeout=80)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=10)
                    raise TimeoutError("FL render timed out")
                if code:
                    raise RuntimeError(f"FL exited with {code}")
            deadline = time.monotonic() + 15
            while running() and time.monotonic() < deadline:
                time.sleep(.1)
            if running():
                raise RuntimeError(f"Processes still running: {running()}")
        finally:
            current, _ = winreg.QueryValueEx(key, "Shared data")
            if current != temporary:
                raise RuntimeError("Shared data changed independently; original was not overwritten")
            winreg.SetValueEx(key, "Shared data", 0, kind, original)
    if hashlib.sha256(flp.read_bytes()).hexdigest() != before:
        raise RuntimeError("FL modified the laboratory project")
    wav = output / "tail.wav"
    if not wav.is_file():
        raise FileNotFoundError(wav)
    trace = (LABROOT / "trace.log").read_text(encoding="utf-8")
    if "module=FL Rust Wrapper Lab " not in trace:
        raise RuntimeError("FL did not load the uniquely identified lab wrapper")
    print("\n".join(line for line in trace.splitlines() if "tail_samples_" in line))
    print(f"project_sha256={before} wav_bytes={wav.stat().st_size}")


if __name__ == "__main__":
    main()
