"""Compare ordinary FL playback using only the pinned TR-808 lab projects."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
import winreg
import xml.etree.ElementTree as ET

from fl_studio_mcp.fl_windows import MAIN_FORM_CLASS, _post_keys, _user32, _windows
from fl_studio_mcp.live_audio import capture_live
import numpy as np
from scipy.io import wavfile

from check_fl_session import running
from recover_native import require
from tail_effect_fl import load_script


def wait_for_project(proc, project, module_paths, trace, binary, worker, fixture):
    user32 = _user32()
    deadline = time.monotonic() + 35
    expected_mode = project.stem
    last_windows = []
    while proc.poll() is None and time.monotonic() < deadline:
        last_windows = [(hwnd, cls, title) for hwnd, cls, title, pid in _windows(user32) if pid == proc.pid]
        modules = set(path.lower() for path in module_paths(proc.pid))
        main = [hwnd for hwnd, cls, title in last_windows
                if cls == MAIN_FORM_CLASS and title.casefold().startswith(expected_mode + ".flp")]
        if main and expected_mode == "stock" and fixture.observes_tr808(modules):
            require(str(binary).lower() not in modules, "Stock FL loaded the bridge")
            return user32, main[0]
        if main and expected_mode == "wrapped" and str(binary).lower() in modules and trace.is_file():
            require(not fixture.observes_tr808(modules), "Wrapped FL loaded TR-808 directly")
            for pid in set(re.findall(r"load_ready pid=(\d+)", trace.read_text(errors="replace"))):
                inner = set(path.lower() for path in module_paths(int(pid)))
                if str(worker).lower() in inner and fixture.observes_tr808(inner):
                    return user32, main[0]
        time.sleep(.15)
    raise RuntimeError(f"Expected project and modules did not load for {expected_mode}: {last_windows}")


def envelope(path):
    rate, pcm = wavfile.read(path)
    require(pcm.ndim == 2 and pcm.shape[1] == 2 and pcm.dtype == np.float32
            and np.isfinite(pcm).all(), "Expected finite stereo float32 WASAPI capture")
    magnitude = np.max(np.abs(pcm), axis=1)
    audible = np.flatnonzero(magnitude > 16 / 32768)
    require(audible.size > 0, "No test hit in the FL process capture")
    onset = int(audible[0])
    require(onset >= rate // 10 and len(pcm) - onset >= rate, "Capture truncated the reference hit")
    hit = magnitude[onset:onset + rate // 2]
    above = np.flatnonzero(hit > 512 / 32768)
    require(above.size > 0 and above[-1] < len(hit) - 1, "The captured hit did not cross both sides of the comparison threshold")
    peak = float(np.max(hit))
    relative = np.flatnonzero(hit > peak * .0625)
    return {
        "rate": str(rate), "capture_frames": str(len(pcm)), "onset_frame": str(onset),
        "peak": f"{peak:.9f}", "last_above_512_relative_to_onset": str(above[-1]),
        "last_above_peak_sixteenth_relative_to_onset": str(relative[-1]),
        "hit_rms": f"{np.sqrt(np.mean(hit.astype(np.float64) ** 2)):.9f}",
        "rms_100_to_300_ms": f"{np.sqrt(np.mean(hit[rate // 10:rate * 3 // 10].astype(np.float64) ** 2)):.9f}",
    }


def run_case(out, project, fixture, binary, worker, module_paths, stop_process):
    folder = out / project.stem
    folder.mkdir()
    trace = folder / "engine.log"
    wav = folder / "capture.wav"
    host = folder / "host-notes.log"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("FL_WRAPPER_", "FL_FIXTURE_"))}
    env.update(LOCALAPPDATA=str(out / "localappdata"), FL_WRAPPER_TRACE=str(trace),
               FL_WRAPPER_LIFECYCLE_TRACE=str(host))
    require(not running(), "Another FL or worker is running")
    proc = subprocess.Popen([fixture.FL, str(project)], env=env, creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        user32, hwnd = wait_for_project(proc, project, module_paths, trace, binary, worker, fixture)
        time.sleep(1)
        with ThreadPoolExecutor(max_workers=1) as pool:
            capture = pool.submit(capture_live, 3.5, wav, backend="wasapi_process",
                                  device=proc.pid, strict_fl_only=True)
            time.sleep(.85)
            if capture.done():
                capture.result()
                raise RuntimeError("Capture finished before starting transport")
            _post_keys(user32, hwnd, [0x20])
            time.sleep(1.05)
            _post_keys(user32, hwnd, [0x20])
            info = capture.result(timeout=12)
        source = info["capture_provenance"]
        require(source["isolated_to_fl"] and not source["fallback_used"], "Capture was not isolated to FL")
        row = ET.Element("run", mode=project.stem, backend=source["backend"], isolated_to_fl="true",
                         fallback_used="false", capture_sha256=fixture.digest(wav.read_bytes()), **envelope(wav))
        require(user32.PostMessageW(hwnd, 0x0010, 0, 0), "Could not close the lab FL window")
        require(proc.wait(timeout=12) == 0, "FL did not close normally")
        if project.stem == "wrapped":
            notes = [dict(token.split("=", 1) for token in line.split())
                     for line in re.findall(r"phase=process_note (.*)", host.read_text())]
            require([(note["type"], note["pitch"]) for note in notes] == [("0", "36"), ("1", "36")],
                    "Expected exactly one note-on/off pair from FL")
            for note in notes:
                ET.SubElement(row, "host-note", note)
            for processed, fallback, invalid in re.findall(
                    r"audio_blocks processed=(\d+) fallback=(\d+) invalid=(\d+)", trace.read_text())[-1:]:
                row.attrib.update(processed_blocks=processed, fallback_blocks=fallback, invalid_blocks=invalid)
        print(row.attrib, flush=True)
        return row
    finally:
        stop_process(proc)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    fixture = load_script("tr808_trace", "scripts/tr808-trace-r03.py")
    lab = load_script("tail_lab", "scripts/tail-fl-lab.py")
    control = load_script("tail_control", "scripts/tail-fl-control.py")
    gui = load_script("parameter_gui_lab", "scripts/parameter-gui-lab.py")
    out = args.output.resolve()
    require((fixture.ROOT / "target").resolve() in out.parents and not out.exists(), "Use a fresh folder under target")
    require(not running(), "Close FL and finish other worker tests")
    out.mkdir()
    profile = out / "userdata"
    shutil.copytree(lab.SOURCE, profile)
    build = fixture.ROOT / "target/tr808-trace-build/release"
    _, binary = fixture.bundle(out, fixture.NAME, build / "fl_wrapper.dll", build / "fl-wrapper-worker.exe")
    worker = binary.with_name("fl-wrapper-worker.exe")
    fixture.redirect(profile / "FL Studio/Presets/Plugin database/Installed", "Generators", fixture.NAME, binary)
    report = ET.Element("tr808_live", component_sha256=fixture.COMPONENT)
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, lab.KEY, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
        initial, kind = winreg.QueryValueEx(key, "Shared data")
        temporary = str(profile) + "\\"
        require(not running(), "FL started independently")
        try:
            winreg.SetValueEx(key, "Shared data", 0, kind, temporary)
            for mode, data in fixture.projects(fixture.ROOT / "target/tr-editor-r03", binary).items():
                project = out / (mode + ".flp")
                with project.open("xb") as file:
                    file.write(data)
                report.append(run_case(out, project, fixture, binary, worker, control.module_paths, gui.stop_process))
                require(project.read_bytes() == data, "Test FLP changed")
        finally:
            require(not running(), "Test FL or worker is still running")
            require(winreg.QueryValueEx(key, "Shared data")[0] == temporary, "Shared data changed independently")
            winreg.SetValueEx(key, "Shared data", 0, kind, initial)
    ET.indent(report)
    ET.ElementTree(report).write(out / "result.xml", encoding="utf-8", xml_declaration=True)


if __name__ == "__main__":
    main()
