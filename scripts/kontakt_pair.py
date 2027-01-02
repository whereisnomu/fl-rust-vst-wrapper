"""Replay a pinned local Kontakt instrument across the three lab inventory entries."""
import argparse
import hashlib
import os
import re
from pathlib import Path
import struct
import xml.etree.ElementTree as ET

from drum_pair import FL, LAB, bridge, installed_setup, make_project, measure, parse, run, samples
from plugin_matrix import BACK, DB

PIANO = "48aff3cfa95c705a98b64dccbcaa8bd09ac30032697c75e5d5ccd13c8099620a"
CID = "4e5453564b696b386f6e74616b742038"
ENTRIES = {"main": "Kontakt 8", "alias": "Kontakt 8_2", "portable": "Kontakt 8"}


def piano_state():
    lab = (LAB.parent / "pdc-live-test/fl-kontakt-state-test.flp").read_bytes()
    if hashlib.sha256(lab).hexdigest() != PIANO:
        raise ValueError("Unexpected lab piano project")
    i = lab.index(b"FLRW\x02")
    path_len, state_len = struct.unpack_from("<II", lab, i + 5)
    offset = i + 30 + path_len
    state = lab[offset:offset + state_len]
    if not state.startswith(b"SSV3") or len(state) != state_len:
        raise ValueError("Missing piano state")
    return state


def favourite(entry, name):
    rel = Path("Instrument") / (name + ".fst")
    portable = entry == "portable"
    source = DB / "Installed/Generators/VST3" / rel.name if portable else BACK / rel
    raw = source.read_bytes()
    fields = parse(raw)[1]
    root = Path("C:/Program Files/Common Files/VST3")
    expected = (root / "Kontakt 8 Portable" if portable else root) / "Kontakt 8.vst3"
    if fields[52].hex() != CID or Path(fields[55].decode()) != expected:
        raise ValueError("Unexpected Kontakt target")
    if not portable and (DB / "Generators" / rel).read_bytes() != bridge(raw, label=name + " (Rust)"):
        raise ValueError("Unexpected active favourite")
    return raw


def wait_us(path):
    events = path.read_text(encoding="utf-8")
    def stamp(event):
        (value, pid), = re.findall(r"^unix_us=(\d+) pid=(\d+) [^\n]*? " + re.escape(event), events, re.M)
        return int(value), pid
    error = "worker response to request 4 timed out"
    start, host = stamp("load_failed " + error)
    end, other = stamp("offline_failed status=Load failed: " + error)
    if host != other or end < start:
        raise ValueError("Unrelated timeout events")
    return end - start


def validate_kontakt(report, digest, *, before=False):
    if (report.tag != "kontakt" or report.get("setup_sha256") != digest or
            report.get("lab_sha256") != PIANO or report.get("cid") != CID):
        raise ValueError("Wrong installer or piano fixture")
    expected = [(entry, state) for entry in ENTRIES for state in ("empty", "piano")]
    if before:
        expected.extend([("portable", "piano")] * 2)
    if len({r.get("project_sha256") for r in report}) != 6:
        raise ValueError("Missing or different Kontakt fixture")
    for row, (entry, state) in zip(report, expected, strict=True):
        negative = entry == "portable" and state == "piano"
        if (row.get("entry") != entry or row.get("state") != state
                or row.tag != ("failure" if negative and before else "run")
                or (row.get("rate"), row.get("width"), row.get("channels")) != ("44100", "2", "2")
                or int(row.get("frames", "0")) < 75600
                or any(not re.fullmatch("[0-9a-f]{64}", row.get(k, ""))
                       for k in ("project_sha256", "pcm_sha256"))):
            raise ValueError("Incomplete Kontakt export")
        if row.tag == "run" and (row.get("loaded") != str(not negative)
                or row.get("remaining") != "0" or row.get("mode") != "wrapped"
                or any(row.get(k) != "True" for k in ("helper", "sync_after_exit"))):
            raise ValueError("Unexpected Kontakt session")
        peaks = list(map(int, row.get("window_peaks", "").split(",")))
        onset, peak = int(row.get("first_frame", "-2")), int(row.get("peak", "-1"))
        if len(peaks) != 8 or min(peaks) < 0 or max(peaks) > peak:
            raise ValueError("Invalid Kontakt windows")
        if negative:
            delay = int(row.get("extra_wait_us", "-1"))
            if (row.get("failure") != "SetState_timeout" or
                    not (delay > 8_000_000 if before else 0 <= delay < 250_000)):
                raise ValueError("Unexpected wait after SetState timeout")
        if negative or state == "empty":
            if (peak, onset) != (0, -1):
                raise ValueError("Unexpected signal")
        elif not 0 <= onset < 9450 or min(peaks) <= 16:
            raise ValueError("Missing Piano Uno signal")
    if report[1].get("pcm_sha256") != report[3].get("pcm_sha256"):
        raise ValueError("Kontakt aliases rendered differently")


def export(output, older_portable, module=None):
    digest = installed_setup()
    instrument = piano_state()
    marker = Path(os.environ["LOCALAPPDATA"]) / "FLRustWrapper/last-sync.txt"
    report = ET.Element("kontakt", setup_sha256=digest, lab_sha256=PIANO, cid=CID)
    if module:
        binary = module / "Contents/x86_64-win" / module.name
        report.set("candidate_sha256", hashlib.sha256(binary.read_bytes()).hexdigest())
    output.mkdir()
    for entry, name in ENTRIES.items():
        raw = favourite(entry, name)
        folder = output / entry
        folder.mkdir()
        for state, data in (("empty", b""), ("piano", instrument)):
            dest = folder / state
            dest.mkdir()
            project = dest / (state + ".flp")
            preset = bridge(raw, module=module, label=name + " (Rust)", component_state=data)
            content = make_project(LAB.read_bytes(), preset, name)
            with project.open("xb") as file:
                file.write(content)
            negative = older_portable and entry == "portable" and state == "piano"
            row = run(FL, project, dest, marker, True, allow_silence=True,
                      expected_fault="timeout" if negative else None)
            if module:
                trace = (dest / "wrapped/trace.log").read_text(encoding="utf-8")
                starts = re.findall(r" export_start instance=([0-9a-f]{16}) attempt=(\d+) revision=(\d+) module=(.+)$", trace, re.M)
                if (not starts or any(Path(s[3]) != binary for s in starts)
                        or hashlib.sha256(binary.read_bytes()).hexdigest() != report.get("candidate_sha256")):
                    raise ValueError("FL did not confirm the requested candidate")
                for fault in row:
                    if tuple(fault.get(k) for k in ("instance", "attempt", "revision")) not in {s[:3] for s in starts}:
                        raise ValueError("Failure does not match an observed attempt")
                row.set("candidate_passes", str(len(starts)))
            row.attrib.update(measure(samples(dest / "wrapped" / (state + ".wav"))),
                              entry=entry, state=state, project_sha256=hashlib.sha256(content).hexdigest())
            if negative:
                row.set("failure", "SetState_timeout")
                row.set("extra_wait_us", str(wait_us(dest / "wrapped/trace.log")))
            peak = int(row.get("peak"))
            if (peak == 0) != (state == "empty" or negative):
                raise ValueError("Unexpected Kontakt signal")
            print(entry, state, row.attrib, flush=True)
            report.append(row)
            ET.indent(report)
            ET.ElementTree(report).write(output / "kontakt-sessions.xml", encoding="utf-8", xml_declaration=True)
    if installed_setup() != digest:
        raise RuntimeError("Installer changed during test")
    if older_portable:
        validate_kontakt(report, digest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--module", type=Path, help="Local candidate VST3 bundle, verify actual FL load path")
    parser.add_argument("--older-portable", action="store_true",
                        help="Expect the local 8.12 Portable to reject the 8.13 state")
    args = parser.parse_args()
    export(args.output.resolve(), args.older_portable, args.module.resolve(strict=True) if args.module else None)
