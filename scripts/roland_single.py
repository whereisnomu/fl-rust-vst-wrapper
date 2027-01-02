"""Compare a single short D-50 note through stock FL and the installed bridge."""
import argparse
import hashlib
import os
from pathlib import Path
import struct
import xml.etree.ElementTree as ET

from drum_pair import DB, FL, LAB, ROOT, TONE, installed_setup, make_project, run, samples, score, u32
from menu_bridge import varint
from roland_pair import CLASS, COMPONENT, SESSION, attack, digest, last_signal, presets
from recover_native import require


def single_note(project, lead):
    original = score()
    require(project.count(original) == 1, "Expected one pinned score")
    note = bytearray(original[-192:-168])
    struct.pack_into("<I", note, 0, lead)
    replacement = b"\xe0" + varint(len(note)) + note
    result = project.replace(original, replacement, 1)
    return result[:18] + u32(len(result) - 22) + result[22:]


def export(output, lead, reverse=False):
    setup = installed_setup()
    template = LAB.read_bytes()
    raw, routes = presets((DB / "Installed/Generators/VST3/D-50.fst").read_bytes(),
                          (ROOT / "target/rust-roland-restore.flp").read_bytes())
    report = ET.Element("roland_single", setup_sha256=setup, template_sha256=TONE,
                        fixture_sha256=SESSION, component_sha256=digest(raw), cid=CLASS.hex(),
                        note_count="1", note_duration_ticks="24", lead_ticks=str(lead), threshold="512")
    require(digest(raw) == COMPONENT, "Unexpected component")
    marker = Path(os.environ["LOCALAPPDATA"]) / "FLRustWrapper/last-sync.txt"
    output.mkdir()
    pairs = list(zip(("stock", "wrapped"), routes, strict=True))
    for mode, preset in reversed(pairs) if reverse else pairs:
        folder = output / mode
        folder.mkdir()
        data = single_note(make_project(template, preset, "D-50"), lead)
        project = folder / "notes.flp"
        with project.open("xb") as f:
            f.write(data)
        row = run(FL, project, folder, marker, mode == "wrapped")
        track = samples(folder / mode / "notes.wav")
        require(hashlib.sha256(track.tobytes()).hexdigest() == row.get("pcm_sha256"), "WAV changed")
        row.attrib.update(attack(track, lead * 9450 // 48))
        row.set("last_above_512", str(last_signal(track)))
        row.set("peak", str(max(map(abs, track))))
        row.set("project_sha256", digest(data))
        report.append(row)
        ET.indent(report)
        ET.ElementTree(report).write(output / "roland-single.xml", encoding="utf-8", xml_declaration=True)
        print(mode, row.attrib, flush=True)
    require(installed_setup() == setup, "Installation changed during test")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--lead", type=int, choices=(0, 24), default=0)
    parser.add_argument("--reverse", action="store_true")
    args = parser.parse_args()
    export(args.output.resolve(), args.lead, args.reverse)
