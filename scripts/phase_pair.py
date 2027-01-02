"""Replay empty and manually edited lab projects in FL Studio. No user project edits."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import xml.etree.ElementTree as ET

from drum_pair import FL, LAB, installed_setup, make_project, measure, run, samples
from plugin_matrix import DB, inventory

FORMATS = {"VST2": b"Phase Plant.dll", "VST3": b"Phase Plant.vst3"}


def fixtures():
    active = [p for p in inventory() if p["kind"] == "instrument" and p["name"] == "Phase Plant"]
    result = {}
    for fmt, marker in FORMATS.items():
        match, = [p for p in active if p["format"] == fmt]
        preset = (DB / match["entry"]).read_bytes()
        if marker not in preset:
            raise ValueError(f"Unexpected {fmt} target")
        result[fmt] = make_project(LAB.read_bytes(), preset, "Phase Plant")
    return result


def generate(folder):
    projects = fixtures()
    folder.mkdir()
    for fmt, data in projects.items():
        with (folder / f"phase{fmt[-1]}.flp").open("xb") as file:
            file.write(data)


def validate_phase(report, digest):
    if (report.tag != "phase_plant" or report.get("setup_sha256") != digest
            or len(report) != 4 or len({r.get("project_sha256") for r in report}) != 4):
        raise ValueError("Invalid Phase Plant projects or installer")
    for row, (state, fmt) in zip(report, ((s, f) for s in ("empty", "analog") for f in FORMATS),
                                 strict=True):
        if (row.tag != "run" or row.get("format") != fmt or row.get("state") != state
                or row.get("mode") != "wrapped" or row.get("remaining") != "0"
                or any(row.get(k) != "True" for k in ("loaded", "helper", "sync_after_exit"))
                or any(not re.fullmatch("[0-9a-f]{64}", row.get(k, ""))
                       for k in ("pcm_sha256", "project_sha256"))
                or (row.get("rate"), row.get("width"), row.get("channels")) != ("44100", "2", "2")
                or int(row.get("frames", "0")) < 75600):
            raise ValueError("Incomplete Phase Plant session")
        windows = list(map(int, row.get("window_peaks", "").split(",")))
        peak, onset = int(row.get("peak", "-1")), int(row.get("first_frame", "-1"))
        if len(windows) != 8 or max(windows) > peak or min(windows) < 0:
            raise ValueError("Invalid Phase Plant windows")
        if state == "empty":
            if (peak, onset) != (0, -1):
                raise ValueError("Unexpected sound from empty generator")
        elif min(windows) <= 16 or not 0 <= onset < 9450:
            raise ValueError("Missing oscillator after FLP reload")


def export(source, output):
    digest = installed_setup()
    original = fixtures()
    marker = Path(os.environ["LOCALAPPDATA"]) / "FLRustWrapper/last-sync.txt"
    report = ET.Element("phase_plant", setup_sha256=digest)
    output.mkdir()
    for state in ("empty", "analog"):
        folder = output / state
        folder.mkdir()
        for fmt, target in FORMATS.items():
            name = f"phase{fmt[-1]}"
            if state == "empty":
                project = folder / (name + ".flp")
                with project.open("xb") as file:
                    file.write(original[fmt])
            else:
                project = source / (name + ".flp")
            data = project.read_bytes()
            if (data.count(b"Phase Plant.") != 1 or target not in data
                    or b"FL Rust Wrapper.vst3" not in data
                    or (state == "analog" and data == original[fmt])):
                raise ValueError("Expected the matching edited Phase Plant lab project")
            dest = folder / name
            dest.mkdir()
            row = run(FL, project, dest, marker, True, allow_silence=True)
            row.attrib.update(measure(samples(dest / "wrapped" / (name + ".wav"))),
                              format=fmt, state=state, project_sha256=hashlib.sha256(data).hexdigest())
            print(row.attrib, flush=True)
            report.append(row)
    ET.indent(report)
    with (output / "phase-sessions.xml").open("xb") as out:
        ET.ElementTree(report).write(out, encoding="utf-8", xml_declaration=True)
    validate_phase(report, installed_setup())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lab", type=Path, help="Local trusted lab folder")
    parser.add_argument("--export", type=Path, help="After adding Analog in FL, compare both states in a new folder")
    args = parser.parse_args()
    if args.export:
        export(args.lab.resolve(strict=True), args.export.resolve())
    else:
        generate(args.lab.resolve())
