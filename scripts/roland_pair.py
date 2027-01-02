"""FL 26.2.2 paired exports with the same D-50 component bytes and note offsets."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import struct
import xml.etree.ElementTree as ET

from drum_pair import (DB, FL, LAB, ROOT, TONE, bridge, installed_setup, make_project,
                       measure, parse, run, samples, score, u32)
from preset_import import encode
from recover_native import fields, pack, require, unwrap

SESSION = "8785eed8ab5909391b772c7a88460c329c9ffadecfe742c8d047034dec34a7ad"
CLASS = bytes.fromhex("88994f4ba536774dbb76b380ca2aa909")
BINARY = Path("C:/Program Files/Common Files/VST3/Roland Cloud/D-50.vst3")
OFFSETS = {"start": 0, "lead": 24}
COMPONENT = "315ea91afd19697214808eee356a9e6c790424e5e43becab9f73cdc81571b30f"


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def presets(favourite, saved):
    require(digest(saved) == SESSION, "Wrong Roland lab fixture")
    prefix, outer = parse(favourite)
    require(outer[52] == CLASS and outer[54] == b"D-50" and outer[56] == b"Roland Cloud"
            and Path(outer[55].decode()) == BINARY, "Unexpected D-50 entry")
    i = saved.index(b"FLRW\x02")
    n, size = struct.unpack_from("<II", saved, i+5)
    blob = saved[i:i+30+n+size]
    raw = unwrap(blob, outer)
    require(digest(raw) == COMPONENT, "Unexpected saved patch")
    wrapped = bridge(favourite, component_state=blob[30+n:])
    inner = fields(parse(wrapped)[1][53], 1)
    require(inner[3] == blob, "Unexpected component envelope")
    del inner[4]  # Omit bridge-specific parameter IDs on the stock route.
    inner[3] = raw
    stock = encode(prefix, 8, outer | {53: pack(1, inner)})
    require(fields(parse(stock)[1][53], 1)[3] == raw, "State not preserved")
    return raw, (stock, wrapped)


def shift(data, ticks):
    original = score()
    require(data.count(original) == 1 and ticks in OFFSETS.values(), "Invalid note offset")
    shifted = bytearray(original)
    for i in range(len(original) - 8*24, len(original), 24):
        stamp = struct.unpack_from("<I", original, i)[0]
        struct.pack_into("<I", shifted, i, stamp + ticks)
    return data.replace(original, bytes(shifted))


def attack(track, note):
    # Track the loud attack separately from low-level noise and synth tails.
    # Don't count energy from the second note or the pre-note interval.
    require(len(track) >= 2 * (note + 9450), "Short first window")
    window = track[2*note:2*(note+9450)]
    return dict(note_peak=str(max(map(abs, window))),
                attack_frame=str(next((i//2 for i, x in enumerate(window) if abs(x) > 512), -1)))


def last_signal(track):
    # Frame indices, inclusive. Use the same threshold for both stereo channels.
    return next((i // 2 for i in range(len(track) - 1, -1, -1) if abs(track[i]) > 512), -1)


def validate_run(row, mode, name, before):
    require(row.tag == "run" and row.get("mode") == mode
            and row.get("rate") == "44100" and row.get("channels") == row.get("width") == "2"
            and int(row.get("frames", "0")) >= 75600 and row.get("remaining") == "0"
            and all(row.get(k) == str(mode == "wrapped") for k in ("loaded", "helper", "sync_after_exit"))
            and all(re.fullmatch("[0-9a-f]{64}", row.get(k, "")) for k in ("project_sha256", "pcm_sha256")),
            "Unverified D-50 export")
    peak = int(row.get("note_peak", "-1"))
    onset = int(row.get("attack_frame", "-2"))
    require(0 <= peak <= int(row.get("peak", "-1")) <= 32768
            and (0 <= onset < 9450 if peak > 512 else onset == -1), "Invalid first attack")
    if name != "lead":
        require(str(peak) == row.get("window_peaks", "").split(",")[0], "Wrong initial peak")
    if name == "lead" or mode == "wrapped":
        if before and name != "lead":
            require(peak < 128, "Baseline no longer exhibits the missed note")
        else:
            require(peak >= 2048 and onset < 4410, "Weak or late first note")


def validate_trials(report, ids):
    require(report.tag == "trials" and report.get("component_sha256") == COMPONENT,
            "D-50 trial patch changed")
    workers = set()
    for candidate, interval in zip(report, ("10ms", "100ms"), strict=True):
        worker = candidate.get("worker_sha256", "")
        require(candidate.tag == "candidate" and candidate.get("interval") == interval
                and re.fullmatch("[a-f0-9]{64}", worker) and worker not in workers,
                "Unexpected D-50 worker")
        workers.add(worker)
        for row, name in zip(candidate, ("start", "repeat", "lead"), strict=True):
            require(row.get("case") == name and row.get("project_sha256") == ids[name == "lead", "wrapped"],
                    "D-50 trial project changed")
            validate_run(row, "wrapped", name, interval == "10ms")


def validate(report, setup, *, before=False):
    require(report.tag == "roland" and re.fullmatch("[0-9a-f]{64}", setup or "")
            and report.get("setup_sha256") == setup
            and report.get("fixture_sha256") == SESSION and report.get("cid") == CLASS.hex()
            and report.get("template_sha256") == TONE and report.get("component_sha256") == COMPONENT,
            "Unmatched D-50 fixture")
    ids = {}
    for case, name in zip(report, ("start", "repeat", "lead"), strict=True):
        require(case.tag == "case" and case.get("name") == name
                and case.get("note_frame") == ("4725" if name == "lead" else "0"), "Unexpected notes")
        order = ("wrapped", "stock") if name == "repeat" else ("stock", "wrapped")
        for row, mode in zip(case, order, strict=True):
            validate_run(row, mode, name, before)
            require(int(case.get("note_frame")) + 7 * 9450 <= int(row.get("last_above_512", "-1"))
                    < int(row.get("frames")), "Incomplete D-50 signal or invalid tail")
            key = (name == "lead", mode)
            require(ids.setdefault(key, row.get("project_sha256")) == row.get("project_sha256"),
                    "Changed repeated project")
    require(len(set(ids.values())) == 4, "Expected two distinct routes at two note offsets")
    return ids


def export(output):
    digest_setup = installed_setup()
    template = LAB.read_bytes()
    favourite = (DB / "Installed/Generators/VST3/D-50.fst").read_bytes()
    raw, routes = presets(favourite, (ROOT / "target/rust-roland-restore.flp").read_bytes())
    marker = Path(os.environ["LOCALAPPDATA"]) / "FLRustWrapper/last-sync.txt"
    report = ET.Element("roland", setup_sha256=digest_setup, fixture_sha256=SESSION,
                        template_sha256=TONE, cid=CLASS.hex(), component_sha256=digest(raw))
    output.mkdir()
    for trial in ("start", "repeat", "lead"):
        ticks = OFFSETS.get(trial, 0)
        folder = output / trial
        folder.mkdir()
        case = ET.SubElement(report, "case", name=trial, note_frame=str(ticks*9450//48))
        for index in ((1, 0) if trial == "repeat" else (0, 1)):
            data = shift(make_project(template, routes[index], "D-50"), ticks)
            project = folder / ("wrapped" if index else "stock")
            project.mkdir()
            path = project / "notes.flp"
            with path.open("xb") as file:
                file.write(data)
            row = run(FL, path, project, marker, bool(index))
            track = samples(project / row.get("mode") / "notes.wav")
            require(digest(track.tobytes()) == row.get("pcm_sha256"), "D-50 WAV changed")
            row.set("last_above_512", str(last_signal(track)))
            row.attrib.update(measure(track))
            row.attrib.update(attack(track, int(case.get("note_frame"))))
            row.set("project_sha256", digest(data))
            print(trial, row.get("mode"), row.get("first_frame"), row.get("window_peaks"), flush=True)
            case.append(row)
        ET.indent(report)
        ET.ElementTree(report).write(output / "roland-attacks.xml", encoding="utf-8", xml_declaration=True)
    require(installed_setup() == digest_setup, "Installation changed during test")
    validate(report, digest_setup)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    export(parser.parse_args().output.resolve())
