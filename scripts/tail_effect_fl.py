"""Run exploratory effect pair in FL using a disposable profile and local modules.

This project contains other plugins; output is exploratory until routing and
the signal at the effect are independently verified.
"""
import argparse
import ctypes
from ctypes import wintypes
import hashlib
import importlib.util
import os
import re
from pathlib import Path
import shutil
import subprocess
import time
import wave
import winreg

import menu_bridge as menu
import tail_effect_project as project
from check_fl_session import running

ROOT = Path(__file__).resolve().parents[1]


def verify_deterministic_pair(renders):
    """Reject silence, incompatible formats and PCM changes in this fixture pair."""
    if set(renders) != {"native", "wrapped"}:
        raise ValueError("Both render modes are required")
    native_format, native_pcm = renders["native"]
    wrapped_format, wrapped_pcm = renders["wrapped"]
    if native_format != wrapped_format:
        raise ValueError("Render formats differ")
    if not any(native_pcm) or not any(wrapped_pcm):
        raise ValueError("Fixture render is silent")
    if native_pcm != wrapped_pcm:
        raise ValueError("Deterministic fixture PCM differs")


def verify_changed_control(render, baseline):
    """The altered effect must audibly affect the same deterministic source."""
    fmt, pcm = render
    baseline_fmt, baseline_pcm = baseline
    if fmt != baseline_fmt or len(pcm) != len(baseline_pcm):
        raise ValueError("Control render formats differ")
    if not any(pcm) or pcm == baseline_pcm:
        raise ValueError("Changed effect state did not change non-silent PCM")


def load_script(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_copied_file(path, data):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetFileAttributesW.argtypes = [wintypes.LPCWSTR]
    kernel.GetFileAttributesW.restype = wintypes.DWORD
    kernel.SetFileAttributesW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
    attrs = kernel.GetFileAttributesW(str(path))
    if attrs == 0xFFFFFFFF or not kernel.SetFileAttributesW(str(path), attrs & ~3):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        path.write_bytes(data)
    finally:
        if not kernel.SetFileAttributesW(str(path), attrs):
            raise ctypes.WinError(ctypes.get_last_error())


def redirect(database, kind, name, binary):
    fst = database / kind / "VST3" / (name + ".fst")
    prefix, fields = menu.parse(fst.read_bytes())
    old, new = fields[55], str(binary).encode("utf-8")
    fields[55] = new
    body = menu.u32(8) + b"".join(menu.chunk(k, v) for k, v in fields.items())
    data = prefix + b"\xd5" + menu.varint(len(body)) + body
    fst.write_bytes(data[:18] + menu.u32(len(data) - 22) + data[22:])
    # FL can index an effect under both categories. Redirect every matching
    # copied favourite, otherwise the second entry can resolve to the installed
    # module despite the Effects entry and the aggregate index being updated.
    for other in database.rglob(name + ".fst"):
        if other == fst:
            continue
        other_prefix, other_fields = menu.parse(other.read_bytes())
        if other_fields.get(55) != old:
            continue
        other_fields[55] = new
        other_body = menu.u32(8) + b"".join(menu.chunk(k, v) for k, v in other_fields.items())
        other_data = other_prefix + b"\xd5" + menu.varint(len(other_body)) + other_body
        write_copied_file(other, other_data[:18] + menu.u32(len(other_data) - 22) + other_data[22:])
        other_nfo = other.with_suffix(".nfo")
        if other_nfo.exists():
            nfo_data = other_nfo.read_bytes()
            if old not in nfo_data:
                raise RuntimeError(f"Missing original path in copied index: {other_nfo}")
            write_copied_file(other_nfo, nfo_data.replace(old, new))
    for path in (database / ".Plugins.ini", fst.with_suffix(".nfo")):
        data = path.read_bytes()
        if old not in data:
            raise RuntimeError(f"Missing original path in copied index: {path}")
        write_copied_file(path, data.replace(old, new))


def bundle(root, name, dll, worker=None):
    folder = root / (name + ".vst3")
    binary = folder / "Contents/x86_64-win" / folder.name
    binary.parent.mkdir(parents=True)
    shutil.copy2(dll, binary)
    if worker:
        shutil.copy2(worker, binary.parent / "fl-wrapper-worker.exe")
    return folder, binary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--wrapped-only", action="store_true", help="route both fixture effects through the local wrapper")
    parser.add_argument("--pair-all", action="store_true", help="compare both fixtures directly and through the wrapper")
    parser.add_argument("--deterministic", action="store_true", help="replace the Odin source with the test instrument")
    parser.add_argument("--gain", type=float, choices=(0.0, 1.0), help="override wrapped fixture state for signal control")
    parser.add_argument("--gains", type=float, choices=(0.0, 1.0), nargs=2, help="independent gains in project order")
    parser.add_argument("--echo-frames", type=int, default=8192, choices=(0, 8192))
    parser.add_argument("--fixture-latency", type=int, choices=(0, 512),
                        help="override latency for every fixture instance")
    parser.add_argument("--delayed-effect", action="store_true",
                        help="use separately built 512-frame effect fixture without overriding instruments")
    parser.add_argument("--separate-controller", action="store_true",
                        help="use separately built fixture with independent controller and processor state")
    parser.add_argument("--trace-effect-latency", action="store_true",
                        help="use the diagnostic effect wrapper build")
    parser.add_argument("--third-party-gain", action="store_true", help="compare the saved kHs Gain instance directly and through the local wrapper")
    parser.add_argument("--gain-state", choices=("0", "1"), help="replace the saved kHs Gain state in both isolated projects")
    parser.add_argument("--baseline-wav", type=Path, help="compare changed-state native PCM with a prior neutral control WAV")
    parser.add_argument("--worker", type=Path, help="use a locally built worker from target for both wrappers")
    parser.add_argument("--instrument-wrapper", type=Path, help="use a local instrument wrapper from target")
    parser.add_argument("--effect-wrapper", type=Path, help="use a local effect wrapper from target")
    parser.add_argument("--context-observer", action="store_true", help="use the isolated transport observer and protocol-6 wrapper builds")
    parser.add_argument("--dynamic-tail", action="store_true", help="use the dynamic-tail fixture and protocol-6 wrapper builds")
    parser.add_argument("--dynamic-tail-separated", action="store_true", help="use dynamic-tail fixture with separate controller and processor")
    parser.add_argument("--controller-tail-observer", action="store_true", help="use separate processor state while tail observes controller state")
    parser.add_argument("--runtime-shared-gain", action="store_true", help="use fixture supporting a runtime switch for the audio gain storage")
    parser.add_argument("--fixture", type=Path, help="use a locally built fixture from target")
    args = parser.parse_args()
    if args.baseline_wav and args.gain_state is None:
        parser.error("--baseline-wav requires --gain-state")
    if args.gain_state is not None and not args.third_party_gain:
        parser.error("--gain-state requires --third-party-gain")
    if args.third_party_gain and (not args.pair_all or not args.deterministic or not args.trace_effect_latency or args.echo_frames != 0 or args.delayed_effect or args.fixture_latency is not None):
        parser.error("--third-party-gain requires --pair-all --deterministic --trace-effect-latency --echo-frames 0 and default fixture latency")
    if args.delayed_effect and args.fixture_latency is not None:
        parser.error("--delayed-effect requires the per-plugin defaults")
    if args.separate_controller and not args.delayed_effect:
        parser.error("--separate-controller requires --delayed-effect")
    if args.pair_all and (args.wrapped_only or args.gain is not None or args.gains is not None):
        parser.error("--pair-all cannot be combined with wrapped-only or gain overrides")
    if args.gains is not None and (not args.wrapped_only or args.gain is not None):
        parser.error("--gains requires --wrapped-only and cannot be combined with --gain")
    if args.context_observer and (not args.pair_all or not args.deterministic or args.third_party_gain or args.delayed_effect or args.separate_controller):
        parser.error("--context-observer requires --pair-all --deterministic and the observer fixture")
    if args.dynamic_tail_separated and not args.dynamic_tail:
        parser.error("--dynamic-tail-separated requires --dynamic-tail")
    if args.controller_tail_observer and not args.dynamic_tail_separated:
        parser.error("--controller-tail-observer requires --dynamic-tail-separated")
    if args.runtime_shared_gain and not args.controller_tail_observer:
        parser.error("--runtime-shared-gain requires --controller-tail-observer")
    if args.fixture and not args.runtime_shared_gain:
        parser.error("--fixture requires --runtime-shared-gain")
    if args.dynamic_tail and (not args.pair_all or not args.deterministic or args.context_observer or args.third_party_gain or args.delayed_effect or args.separate_controller):
        parser.error("--dynamic-tail requires --pair-all --deterministic and the dynamic fixture")
    worker = (args.worker or ROOT / "target/release/fl-wrapper-worker.exe").resolve(strict=True)
    if not worker.is_relative_to((ROOT / "target").resolve()) or worker.suffix.lower() != ".exe":
        parser.error("worker must be an executable inside target")
    for candidate in (args.instrument_wrapper, args.effect_wrapper):
        if candidate is not None:
            path = candidate.resolve(strict=True)
            if not path.is_relative_to((ROOT / "target").resolve()) or path.suffix.lower() != '.dll':
                parser.error('wrapper must be a DLL inside target')
    out = args.output.resolve()
    if not out.is_relative_to((ROOT / "target").resolve()) or out == (ROOT / "target").resolve():
        parser.error("Expected new directory within target")
    if running():
        raise RuntimeError("Another FL or worker is running")
    lab = load_script("tail_lab", "scripts/tail-fl-lab.py")
    control = load_script("tail_control", "scripts/tail-fl-control.py")
    source = (ROOT / "target/hybrid-output/effect.flp").read_bytes()
    out.mkdir()
    profile = out / "userdata"
    shutil.copytree(lab.SOURCE, profile)
    instrument_dll = (ROOT / "target/context-instrument-build/release/fl_wrapper.dll"
                      if args.context_observer or args.dynamic_tail else ROOT / "target/release/fl_wrapper.dll")
    if args.instrument_wrapper:
        instrument_dll = args.instrument_wrapper.resolve(strict=True)
    inst, inst_binary = bundle(out, "FL Rust Wrapper", instrument_dll, worker)
    effect_build = "tail-effect-latency-trace-build" if args.trace_effect_latency else "tail-effect-build"
    fixture_build = ("tail-effect-separated-build" if args.separate_controller else
                     "tail-effect-delayed-build" if args.delayed_effect else "tail-effect-build")
    if args.context_observer or args.dynamic_tail:
        fx_source = ROOT / "target/context-test/wrapper/FL Rust Wrapper Effect.vst3/Contents/x86_64-win/FL Rust Wrapper Effect.vst3"
        fixture_source = (ROOT / ("target/tail-shared-switch-r03-build/release/fl_fixture.dll" if args.runtime_shared_gain else "target/tail-controller-observer-r03-build/release/fl_fixture.dll" if args.controller_tail_observer else "target/tail-dynamic-separated-r03-build/release/fl_fixture.dll" if args.dynamic_tail_separated else "target/tail-dynamic-r03-build/release/fl_fixture.dll") if args.dynamic_tail else
                          ROOT / "target/context-test/test64/Context Observer.vst3/Contents/x86_64-win/Context Observer.vst3")
        if args.fixture:
            fixture_source = args.fixture.resolve(strict=True)
            if not fixture_source.is_relative_to((ROOT / "target").resolve()) or fixture_source.suffix.lower() != ".dll":
                parser.error("--fixture must be a DLL inside target")
        expected_worker = ROOT / "target/context-test/fl-wrapper-worker.exe"
        if hashlib.sha256(worker.read_bytes()).digest() != hashlib.sha256(expected_worker.read_bytes()).digest():
            raise ValueError("Context observer requires the tested protocol-6 worker")
    else:
        fx_source = ROOT / "target" / effect_build / "release/fl_wrapper.dll"
        fixture_source = ROOT / "target" / fixture_build / "release/fl_fixture.dll"
    if args.effect_wrapper:
        fx_source = args.effect_wrapper.resolve(strict=True)
    fx, fx_binary = bundle(out, "FL Rust Wrapper Effect", fx_source, worker)
    fixture, fixture_binary = bundle(out, "FL Wrapper Test Effect", fixture_source)
    scan_env = dict(os.environ, FL_WRAPPER_WORKER=str(worker.resolve()))
    scan = subprocess.run([ROOT / "target/release/fl-probe.exe", fixture, "--scan-list"],
                          env=scan_env, capture_output=True, text=True, timeout=20,
                          creationflags=subprocess.CREATE_NO_WINDOW, check=True)
    expected = "class=53544c4610540201a174824101000002 name=FL Wrapper Test Effect"
    if scan.stdout.splitlines() != [expected]:
        raise RuntimeError(f"Unexpected test effect identity: {scan.stdout!r}")
    inst_fixture, inst_fixture_binary = bundle(out, "FL Wrapper Test",
        ROOT / "target/tail-fl-lab/FL Wrapper Test.vst3/Contents/x86_64-win/FL Wrapper Test.vst3")
    database = profile / "FL Studio/Presets/Plugin database/Installed"
    favourite = (database / "Effects/VST3/FL Wrapper Test Effect.fst").read_bytes()
    instrument_favourite = (database / "Generators/VST3/FL Wrapper Test.fst").read_bytes()
    gain_favourite = None
    gain_target = None
    if args.third_party_gain:
        gain_favourite = (Path(os.environ["LOCALAPPDATA"]) / "FLWrapperTest/menu-originals/Effects/Fx-Tools/kHs Gain.fst").read_bytes()
        gain_target = Path(menu.parse(gain_favourite)[1][55].decode("utf-8")).resolve(strict=True)
    for kind, name, binary in (("Generators", "FL Rust Wrapper", inst_binary),
                               ("Effects", "FL Rust Wrapper Effect", fx_binary),
                               ("Generators", "FL Wrapper Test", inst_fixture_binary),
                               ("Effects", "FL Wrapper Test Effect", fixture_binary)):
        redirect(database, kind, name, binary)
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, lab.KEY, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
        original, kind = winreg.QueryValueEx(key, "Shared data")
        temporary = str(profile) + "\\"
        if running():
            raise RuntimeError("FL started independently")
        try:
            winreg.SetValueEx(key, "Shared data", 0, kind, temporary)
            renders = {}
            for mode in (("wrapped",) if args.wrapped_only else ("native", "wrapped")):
                path = out / (mode + ".flp")
                gains = tuple(args.gains) if args.gains is not None else args.gain
                data = project.make_project(source, favourite, fixture, fx, mode == "wrapped" and not args.third_party_gain, all_effects=args.wrapped_only or args.pair_all, gain=gains)
                if args.deterministic:
                    data = project.replace_odin(data, instrument_favourite, inst_fixture, inst)
                if args.gain_state is not None:
                    data = project.gain_state(data, args.gain_state)
                if args.third_party_gain and mode == "wrapped":
                    data = project.wrap_gain(data, gain_favourite, fx)
                with path.open("xb") as stream:
                    stream.write(data)
                env = {k: v for k, v in os.environ.items() if not k.startswith(("FL_WRAPPER_", "FL_FIXTURE_"))}
                env.update(LOCALAPPDATA=str(out / "localappdata"), FL_FIXTURE_TAIL="0" if args.dynamic_tail else "8192",
                           FL_FIXTURE_ECHO_FRAMES=str(args.echo_frames), FL_WRAPPER_LIFECYCLE_TRACE=str(out / (mode + "-trace.log")),
                           FL_WRAPPER_TRACE=str(out / (mode + "-engine.log")))
                if args.fixture_latency is not None:
                    env["FL_FIXTURE_LATENCY"] = str(args.fixture_latency)
                modules = set()
                worker_modules = set()
                with subprocess.Popen([lab.FL, "/R", "/Ewav", "/O" + str(out), path], env=env,
                                      creationflags=subprocess.CREATE_NO_WINDOW) as proc:
                    # The observer lab has a long tail and can run slower
                    # through the nested bridge; keep this run bounded.
                    deadline = time.monotonic() + (180 if args.context_observer else 80)
                    try:
                        while proc.poll() is None:
                            modules.update(p for p in control.module_paths(proc.pid) if p.lower().endswith(".vst3"))
                            engine_log = out / (mode + "-engine.log")
                            if args.third_party_gain and engine_log.exists():
                                for pid in set(re.findall(r"load_ready pid=(\d+)", engine_log.read_text(errors="replace"))):
                                    worker_modules.update(p for p in control.module_paths(int(pid)) if p.lower().endswith(".vst3"))
                            if time.monotonic() > deadline:
                                raise TimeoutError(f"{mode} FL render timed out")
                            time.sleep(.1)
                        if proc.returncode:
                            raise RuntimeError(f"{mode} FL exited {proc.returncode}")
                    finally:
                        if proc.poll() is None:
                            proc.kill()
                            proc.wait(timeout=10)
                wav = out / (mode + ".wav")
                if not wav.is_file():
                    raise RuntimeError(f"{mode} FL produced no WAV")
                with wave.open(str(wav), "rb") as audio:
                    pcm = audio.readframes(audio.getnframes())
                    renders[mode] = (audio.getparams(), pcm)
                    print(mode, "format", audio.getparams(), "nonzero", any(pcm),
                          "pcm_sha256", hashlib.sha256(pcm).hexdigest(), flush=True)
                print(mode, "observed_modules", sorted(modules), flush=True)
                if args.third_party_gain:
                    print(mode, "worker_modules", sorted(worker_modules), flush=True)
                    target = str(gain_target).lower()
                    found_fl = any(p.lower().startswith(target) for p in modules)
                    found_worker = any(p.lower().startswith(target) for p in worker_modules)
                    if (mode == "native" and not found_fl) or (mode == "wrapped" and (found_fl or not found_worker)):
                        raise RuntimeError("kHs Gain was not observed in the expected process")
                local_fx = str(fx_binary).lower() in {p.lower() for p in modules}
                print(mode, "local_fx_wrapper_observed", local_fx, flush=True)
                if mode == "wrapped" and not local_fx:
                    raise RuntimeError("FL did not load the requested local effect wrapper; export is not a valid local-build test")
                if mode == "native" and args.pair_all and str(fixture_binary).lower() not in {p.lower() for p in modules}:
                    raise RuntimeError("FL did not load the requested native fixture effect")
            if args.deterministic and args.pair_all:
                verify_deterministic_pair(renders)
                print("deterministic_pair_equal true", flush=True)
            if args.baseline_wav:
                baseline = args.baseline_wav.resolve(strict=True)
                if not baseline.is_relative_to((ROOT / "target").resolve()) or baseline.suffix.lower() != ".wav":
                    raise ValueError("Baseline must be a laboratory WAV inside target")
                with wave.open(str(baseline), "rb") as audio:
                    control = (audio.getparams(), audio.readframes(audio.getnframes()))
                verify_changed_control(renders["native"], control)
                print("changed_state_changes_pcm true", flush=True)
        finally:
            current, _ = winreg.QueryValueEx(key, "Shared data")
            if current != temporary:
                raise RuntimeError("Shared data changed independently; not restoring over it")
            winreg.SetValueEx(key, "Shared data", 0, kind, original)


if __name__ == "__main__":
    main()
