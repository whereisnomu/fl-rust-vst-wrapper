"""Local FL 26 paired renders. Only the pinned lab FLP and listed installed VST3s."""
import argparse
import array
import hashlib
import os
from pathlib import Path
import struct
import wave
import xml.etree.ElementTree as ET

from check_fl_session import run
from menu_bridge import bridge, parse, title_event, u32, varint
from plugin_matrix import DB, ROOT
from release_check import NAMES, payload_manifest, verify_session

LAB = ROOT / "target/fl-agent-runtime/live-check/test-profile/test-tone-project.flp"
TONE = "93fab5b47d00c763389c3d2f18723ce42b988c10a43eedb6435a2860562102d5"
FL = Path("C:/Program Files/Image-Line/FL Studio 2026/FL64.exe")
PLUGINS = ("D-50", "TR-808", "TR-606", "TR-707", "TR-727", "TR-909")
KEYS = (36, 38, 42, 46, 36, 38, 42, 46)


def score(note_count=len(KEYS)):
    # FL 26, 96 ticks per quarter. Two groups of four individual test hits.
    notes = bytearray()
    for i, key in enumerate(KEYS[:note_count]):
        note = bytearray.fromhex("0000000000000100000300003c0000007800400040408080")
        struct.pack_into("<I", note, 0, i * 48)
        struct.pack_into("<I", note, 8, 24)
        note[12] = key
        note[19] = 9 if i >= 4 else 0
        note[21] = 100
        notes.extend(note)
    return b"\xe0" + varint(len(notes)) + notes


def make_project(template, favourite, name, *, note_count=len(KEYS)):
    # No parsing or rewriting of user projects. Offsets belong to this exact fixture.
    if hashlib.sha256(template).hexdigest() != TONE:
        raise ValueError("Expected the original lab tone project")
    prefix, fields = parse(favourite)
    if fields[50] != u32(8) + bytes(12) or len(fields[52]) != 16:
        raise ValueError("Expected an instrument")
    plugin = (b"\xc9\x1e" + "Fruity Wrapper\0".encode("utf-16le")
              + template[1209:1227] + b"\x50" + template[1228:1263]
              + title_event(name) + template[1283:1295] + favourite[len(prefix):])
    body = template[22:232] + score(note_count) + template[258:1193] + plugin + template[1758:]
    return template[:18] + u32(len(body)) + body


def samples(path, *, rate=44100):
    with wave.open(str(path), "rb") as wav:
        observed = wav.getsampwidth(), wav.getnchannels(), wav.getframerate()
        if observed != (2, 2, rate):
            raise ValueError(f"{path}: expected stereo PCM16 at {rate} Hz, got {observed}")
        return array.array("h", wav.readframes(wav.getnframes()))


def measure(track, *, rate=44100):
    # Pinned 140 BPM template. A peak in a window may include the kit's
    # running sequencer or a previous tail. It does not prove a MIDI onset.
    frames = round(rate * 30 / 140)
    peaks = [max(map(abs, track[i * 2 * frames:(i + 1) * 2 * frames]), default=0)
             for i in range(len(KEYS))]
    first = next((i // 2 for i, value in enumerate(track) if abs(value) > 16), -1)
    return dict(peak=str(max(map(abs, track), default=0)), first_frame=str(first),
                window_peaks=",".join(map(str, peaks)))


def check_pair(node):
    stock, wrapped = node
    if any(int(row.get("first_frame")) < 0 for row in node):
        raise ValueError("Missing signal")
    if node.get("name") != "D-50":
        if abs(int(wrapped.get("first_frame")) - int(stock.get("first_frame"))) > 32:
            raise ValueError("Drum start outside 32-frame tolerance")
        for a, b in zip(*(map(int, run.get("window_peaks").split(",")) for run in node), strict=True):
            if a <= 16 or not a * .5 <= b <= a * 2:
                raise ValueError("Missing or outlying drum window")


def installed_setup():
    if any(key.startswith("FL_WRAPPER_") for key in os.environ):
        raise RuntimeError("Clear wrapper overrides before running installed checks")
    local = Path(os.environ["LOCALAPPDATA"])
    setup = ROOT / "releases/FL-Rust-Wrapper-Setup.exe"
    digest = hashlib.sha256(setup.read_bytes()).hexdigest()
    expected = payload_manifest(ROOT / "dist", NAMES)
    if payload_manifest(local / "Programs/Common/VST3", NAMES) != expected:
        raise RuntimeError("Installed binaries differ from dist")
    verify_session(local / "FLRustWrapper",
                   Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs/Startup",
                   digest, expected)
    return digest


def render(root, name, template, node, *, note_count=len(KEYS)):
    favourite = (DB / "Installed/Generators/VST3" / (name + ".fst")).read_bytes()
    meta = parse(favourite)[1]
    if meta[54] != name.encode() or meta[56] != b"Roland Cloud":
        raise ValueError("Unexpected installed plugin")
    folder = root / name
    folder.mkdir()
    node.set("cid", meta[52].hex())
    tracks = []
    for mode, preset in [("native", favourite), ("rust", bridge(favourite))]:
        project = folder / (mode + ".flp")
        with project.open("xb") as file:
            file.write(make_project(template, preset, name, note_count=note_count))
        marker = Path(os.environ["LOCALAPPDATA"]) / "FLRustWrapper/last-sync.txt"
        result = run(FL, project, folder, marker, mode == "rust", allow_silence=True)
        wave_path = folder / result.get("mode") / (mode + ".wav")
        track = samples(wave_path)
        result.attrib.update(measure(track))
        if note_count != len(KEYS):
            for threshold in (16, 512):
                last = next((i // 2 for i in range(len(track) - 1, -1, -1)
                             if abs(track[i]) > threshold), -1)
                result.set(f"last_above_{threshold}", str(last))
        print(name, mode, result.attrib, flush=True)
        node.append(result)
        tracks.append(track)
    if len(tracks[0]) == len(tracks[1]):
        node.set("max_delta", str(max(abs(a-b) for a, b in zip(*tracks))))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--plugin", action="append", choices=PLUGINS)
    controls = parser.add_mutually_exclusive_group()
    controls.add_argument("--single", dest="note_count", action="store_const", const=1,
                          help="Render one MIDI note and measure the output tail")
    controls.add_argument("--no-notes", dest="note_count", action="store_const", const=0,
                          help="Check whether the saved pattern plays without MIDI notes")
    parser.set_defaults(note_count=len(KEYS))
    args = parser.parse_args()
    root = args.output.resolve()
    template = LAB.read_bytes()
    report = ET.Element("drums", setup_sha256=installed_setup(),
                        template_sha256=TONE, score_sha256=hashlib.sha256(score(args.note_count)).hexdigest())
    if args.note_count != len(KEYS):
        if not args.plugin:
            args.plugin = PLUGINS[1:]
        report.set("score", "single_note_36" if args.note_count == 1 else "no_notes")
    root.mkdir()
    try:
        for name in args.plugin or PLUGINS:
            render(root, name, template, ET.SubElement(report, "case", name=name),
                   note_count=args.note_count)
        if installed_setup() != report.get("setup_sha256"):
            raise RuntimeError("Installation changed during test")
        for node in report:
            if args.note_count == len(KEYS):
                check_pair(node)
            elif args.note_count == 1 and any(int(row.get("first_frame")) < 0 for row in node):
                raise ValueError(f"Missing single-note signal for {node.get('name')}")
    finally:
        ET.indent(report)
        with (root / "drum-compare.xml").open("xb") as out:
            ET.ElementTree(report).write(out, encoding="utf-8", xml_declaration=True)


if __name__ == "__main__":
    main()
