"""Interactive FL scan and render using uniquely named, temporary VST3 bundles."""
import hashlib
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import time
import winreg

from check_fl_session import running

ROOT = Path(__file__).resolve().parents[1]
LABROOT = ROOT / "target/tail-fl-scan-lab"
VSTROOT = Path(os.environ["LOCALAPPDATA"]) / "Programs/Common/VST3"
NAMES = ("FL Rust Wrapper Lab.vst3", "FL Wrapper Test.vst3")
NATIVE_MANAGER = Path(r"C:\Program Files\Image-Line\FL Studio 2026\System\Tools\Plugin Manager\PluginManager.exe")


def scanner_running():
    result = subprocess.run(["tasklist", "/FI", "IMAGENAME eq ILPluginScanner64.exe", "/NH"],
                            capture_output=True, text=True, check=True,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    return "ILPluginScanner64.exe" in result.stdout


def manifest(directory):
    return {str(p.relative_to(directory)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in directory.rglob("*") if p.is_file()}


def main():
    global LABROOT
    native_copy = os.environ.get("FL_LAB_NATIVE_SCANNER") == "1"
    if native_copy:
        LABROOT = ROOT / "target/tail-fl-native-scan"
        if scanner_running():
            raise RuntimeError("An existing FL scanner is active")
    if running():
        raise RuntimeError("Another FL or worker is running")
    if LABROOT.exists() or any((VSTROOT / name).exists() for name in NAMES):
        raise FileExistsError("Lab directory or temporary plugin already exists")
    spec = importlib.util.spec_from_file_location("tail_lab", ROOT / "scripts/tail-fl-lab.py")
    lab = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lab)
    lab.LABROOT = LABROOT
    lab.plugin_root = lambda: VSTROOT
    LABROOT.mkdir()
    if native_copy:
        shutil.copy2(NATIVE_MANAGER, LABROOT / "PluginManager.exe")
    profile = LABROOT / "userdata"
    shutil.copytree(lab.SOURCE, profile)
    output = LABROOT / "render"
    output.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("FL_WRAPPER_", "FL_FIXTURE_"))}
    env.update(LOCALAPPDATA=str(LABROOT / "localappdata"), FL_FIXTURE_TAIL="8192",
               FL_FIXTURE_ECHO_FRAMES="8192", FL_WRAPPER_LIFECYCLE_TRACE=str(LABROOT / "trace.log"),
               FL_WRAPPER_TRACE=str(LABROOT / "engine.log"))
    created = {}
    try:
        for name in NAMES:
            target = VSTROOT / name
            shutil.copytree(ROOT / "target/tail-fl-lab" / name, target)
            created[target] = manifest(target)
        lab.verify_factory_ids()
        flp = LABROOT / "tail.flp"
        flp.write_bytes(lab.project())
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, lab.KEY, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
            original, kind = winreg.QueryValueEx(key, "Shared data")
            temporary = str(profile) + "\\"
            if running():
                raise RuntimeError("Another FL or worker started before profile switch")
            try:
                winreg.SetValueEx(key, "Shared data", 0, kind, temporary)
                app = LABROOT / "PluginManager.exe" if native_copy else lab.FL
                print("Interactive scan: close the application after scanning; automatic timeout 240 s", flush=True)
                with subprocess.Popen([app], cwd=NATIVE_MANAGER.parent if native_copy else None,
                                      env=env, creationflags=subprocess.CREATE_NO_WINDOW) as proc:
                    try:
                        code = proc.wait(timeout=240)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=10)
                        raise TimeoutError("Interactive FL timed out")
                    if code:
                        raise RuntimeError(f"Interactive FL exited with {code}")
                if native_copy and scanner_running():
                    raise RuntimeError("FL scanner is still active; temporary bundles will be retained")
                deadline = time.monotonic() + 15
                while running() and time.monotonic() < deadline:
                    time.sleep(.1)
                if running():
                    raise RuntimeError("FL or worker remains active")
                print("Interactive FL closed; rendering test project", flush=True)
                with subprocess.Popen([lab.FL, "/R", "/Ewav", "/O" + str(output), flp], env=env,
                                      creationflags=subprocess.CREATE_NO_WINDOW) as proc:
                    try:
                        code = proc.wait(timeout=80)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=10)
                        raise TimeoutError("FL render timed out")
                    if code:
                        raise RuntimeError(f"FL render exited with {code}")
                wav = output / "tail.wav"
                trace = LABROOT / "trace.log"
                if not wav.is_file() or not trace.is_file():
                    raise RuntimeError("Render finished without the expected WAV and wrapper trace")
                if "module=FL Rust Wrapper Lab " not in trace.read_text(encoding="utf-8"):
                    raise RuntimeError("The uniquely identified lab wrapper was not observed")
            finally:
                current, _ = winreg.QueryValueEx(key, "Shared data")
                if current != temporary:
                    raise RuntimeError("Shared data changed independently; not restoring over it")
                winreg.SetValueEx(key, "Shared data", 0, kind, original)
    finally:
        for directory, expected in created.items():
            if directory.exists() and native_copy and scanner_running():
                print(f"Active scanner: temporary bundle retained: {directory}", flush=True)
            elif directory.exists() and manifest(directory) == expected:
                shutil.rmtree(directory)
            elif directory.exists():
                print(f"Changed temporary bundle retained: {directory}", flush=True)
    print("Render and cleanup completed", flush=True)


if __name__ == "__main__":
    main()
