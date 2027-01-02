"""Run a GUI fixture in a disposable FL profile.

Only the process started here is terminated on timeout; the original profile
registry value is restored if it still points at this laboratory profile.
"""
import argparse
import os
import re
from pathlib import Path
import shutil
import subprocess
import time
import winreg

import tail_effect_fl as lab
import tail_effect_project as project
from check_fl_session import running

ROOT = Path(__file__).resolve().parents[1]
def output_dir(run_name):
    # Restrict generated components rather than accepting arbitrary Windows paths.
    if not re.fullmatch(r"parameter-gui-[0-9]{2,6}", run_name):
        raise ValueError("run name must be parameter-gui- followed by 2 to 6 digits")
    return ROOT / "target" / run_name


def stop_file(out, name):
    if name != "stop.txt" and not re.fullmatch(r"stop-[0-9]{2,6}\.txt", name):
        raise ValueError("invalid stop file name")
    path = out / name
    if path.exists():
        raise FileExistsError(path)
    return path


def stop_process(proc):
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=15)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-name", required=True, help="new directory, e.g. parameter-gui-03")
    parser.add_argument("--delayed-effect", action="store_true", help="use the 512-frame delayed effect fixture")
    parser.add_argument("--resume", action="store_true", help="reopen an existing laboratory project and profile")
    parser.add_argument("--stop-name", default="stop.txt", help="unused stop file name for this session")
    args = parser.parse_args()
    OUT = output_dir(args.run_name)
    if running():
        raise RuntimeError("Another FL or worker is running")
    base = lab.load_script("tail_lab", "scripts/tail-fl-lab.py")
    stop = stop_file(OUT, args.stop_name)
    profile = OUT / "userdata"
    path = OUT / "wrapped.flp"
    if args.resume:
        if not profile.is_dir() or not path.is_file():
            raise FileNotFoundError("existing laboratory profile and wrapped.flp are required")
    else:
        OUT.mkdir()
        shutil.copytree(base.SOURCE, profile)
    if not args.resume:
        prepare_project(OUT, profile, path, args.delayed_effect)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("FL_WRAPPER_", "FL_FIXTURE_"))}
    env.update(LOCALAPPDATA=str(OUT / "localappdata"), FL_FIXTURE_ECHO_FRAMES="0",
               FL_WRAPPER_TRACE=str(OUT / "engine.log"))
    run_fl(base, profile, path, stop, env)


def prepare_project(OUT, profile, path, delayed_effect):
    worker = ROOT / "target/release/fl-wrapper-worker.exe"
    inst, inst_binary = lab.bundle(OUT, "FL Rust Wrapper", ROOT / "target/release/fl_wrapper.dll", worker)
    fx, fx_binary = lab.bundle(OUT, "FL Rust Wrapper Effect", ROOT / "target/tail-effect-latency-trace-build/release/fl_wrapper.dll", worker)
    fixture_build = "tail-effect-delayed-build" if delayed_effect else "tail-reject-build"
    fixture, fixture_binary = lab.bundle(OUT, "FL Wrapper Test Effect", ROOT / "target" / fixture_build / "release/fl_fixture.dll")
    _, instrument_binary = lab.bundle(OUT, "FL Wrapper Test", ROOT / "target/tail-fl-lab/FL Wrapper Test.vst3/Contents/x86_64-win/FL Wrapper Test.vst3")
    database = profile / "FL Studio/Presets/Plugin database/Installed"
    favourite = (database / "Effects/VST3/FL Wrapper Test Effect.fst").read_bytes()
    instrument_favourite = (database / "Generators/VST3/FL Wrapper Test.fst").read_bytes()
    for kind, name, binary in (("Generators", "FL Rust Wrapper", inst_binary),
                                ("Effects", "FL Rust Wrapper Effect", fx_binary),
                                ("Generators", "FL Wrapper Test", instrument_binary),
                                ("Effects", "FL Wrapper Test Effect", fixture_binary)):
        lab.redirect(database, kind, name, binary)
    source = (ROOT / "target/hybrid-output/effect.flp").read_bytes()
    data = project.make_project(source, favourite, fixture, fx, True, all_effects=True)
    data = project.replace_odin(data, instrument_favourite, OUT / "FL Wrapper Test.vst3", inst)
    with path.open("xb") as stream:
        stream.write(data)


def run_fl(base, profile, path, stop, env):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base.KEY, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
        original, kind = winreg.QueryValueEx(key, "Shared data")
        temporary = str(profile) + "\\"
        if running():
            raise RuntimeError("FL started independently")
        proc = None
        try:
            winreg.SetValueEx(key, "Shared data", 0, kind, temporary)
            proc = subprocess.Popen([base.FL, str(path)], env=env, creationflags=subprocess.CREATE_NO_WINDOW)
            print(f"FL_PID={proc.pid} PROFILE={temporary}", flush=True)
            deadline = time.monotonic() + 300
            while proc.poll() is None and time.monotonic() < deadline and not stop.exists():
                time.sleep(.2)
        finally:
            try:
                stop_process(proc)
            finally:
                # Never redirect a still-running test instance to the real profile.
                if proc is not None and proc.poll() is None:
                    print("PROFILE_NOT_RESTORED: test FL process is still running", flush=True)
                else:
                    current, _ = winreg.QueryValueEx(key, "Shared data")
                    if current != temporary:
                        raise RuntimeError("Shared data changed independently; original was not overwritten")
                    winreg.SetValueEx(key, "Shared data", 0, kind, original)
                    print("PROFILE_RESTORED", flush=True)

if __name__ == "__main__":
    main()
