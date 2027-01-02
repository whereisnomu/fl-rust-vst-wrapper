"""Produce a genuine non-silent PCM mix despite a failed fixture slot. No FL profile needed."""
import argparse
import os
from pathlib import Path
import re
import subprocess as sp
import wave
import xml.etree.ElementTree as ET

from audio_regression import ROOT, PROBE, EFFECT, WORKER, digest
from check_fl_session import audio_summary, verify_faults


def check(directory):
    if directory.exists():
        raise FileExistsError(directory)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("FL_WRAPPER_", "FL_FIXTURE_"))}
    env.update(FL_WRAPPER_WORKER=str(WORKER), FL_WRAPPER_REPORT_DIR=str(directory))
    with sp.Popen([PROBE, EFFECT, "--export-fault"], cwd=ROOT, env=env, text=True,
                  stdout=sp.PIPE, creationflags=sp.CREATE_NO_WINDOW) as proc:
        try:
            stdout, _ = proc.communicate(timeout=50)
        except sp.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise
    match = re.fullmatch(r"pid=(\d+) instance=([0-9a-f]{16}) revision=(\d+) recovered=1", stdout.strip())
    if proc.returncode or not match or int(match[1]) != proc.pid:
        raise RuntimeError(f"Fixture failed ({proc.returncode}) {stdout}")
    faults = [ET.parse(p).getroot() for p in directory.glob("*.xml")]
    verify_faults(faults, proc.pid, expected="load_failed")
    fault, = faults
    if (fault.get("instance"), fault.get("revision"), fault.get("plugin"),
            fault.get("attempt"), fault.get("frame")) != (match[2], match[3], "missing-lab.vst3", "1", "0"):
        raise ValueError("Wrong instance, attempt, revision or failure")
    wav = directory / "mix.wav"
    with wav.open("xb") as file, wave.open(file, "wb") as stream:
        stream.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
        stream.writeframes((directory / "mix.pcm").read_bytes())
    summary = audio_summary(str(wav))
    if summary["frames"] != "16384":
        raise ValueError("Unexpected mix length")
    report = ET.Element("export_regression", probe_sha256=digest(PROBE), worker_sha256=digest(WORKER),
                        trace="off", instances="2", repeated_failures="2", recovered="true",
                        silence_ok="true", shutdown="true", **summary)
    report.append(fault)
    ET.indent(report)
    with (directory / "export-r01.xml").open("xb") as out:
        ET.ElementTree(report).write(out, encoding="utf-8", xml_declaration=True)
    print(ET.tostring(report, encoding="unicode"))


def kontakt(directory, binary):
    """Local 8.13 favourites and 8.12 Portable from the pinned test inventory."""
    import math
    import struct
    from kontakt_pair import ENTRIES, PIANO, CID, favourite, parse, piano_state
    from plugin_matrix import invoke
    probe = ROOT / "target/release/fl-ui-probe.exe"
    worker = binary.with_name("fl-wrapper-worker.exe")
    report = ET.Element("offline_vst3", probe_sha256=digest(probe), module_sha256=digest(binary),
                        worker_sha256=digest(worker), lab_sha256=PIANO, cid=CID,
                        trace="off", host="fl-ui-probe", rate="44100", frames="49152")
    instrument = piano_state()
    directory.mkdir()
    for entry, name in ENTRIES.items():
        target = parse(favourite(entry, name))[1][55]
        for state, data in (("empty", b""), ("piano", instrument)):
            path = directory / entry / state
            payload = (b"FLRW\x02" + struct.pack("<IIB", len(target), len(data), 1)
                       + bytes.fromhex(CID) + target + data)
            env = {k: v for k, v in os.environ.items()
                   if not k.startswith(("FL_PROBE_", "FL_WRAPPER_", "FL_FIXTURE_"))}
            env.update(FL_WRAPPER_REPORT_DIR=str(path), FL_PROBE_WAIT_JOB="1")
            code, log = invoke([probe, binary, "--offline-state"], env, 55, payload=payload)
            print(entry, state, log, flush=True)
            match = re.search(r"^offline pid=(\d+) failed_blocks=(\d+) peak=([0-9.e+-]+)\r?$", log, re.M)
            if code or not match or "packaged_editor_probe=ok" not in log:
                raise RuntimeError(f"VST3 probe failed ({code})")
            negative = entry == "portable" and state == "piano"
            faults = [ET.parse(p).getroot() for p in path.glob("*.xml")]
            verify_faults(faults, int(match[1]), expected="timeout" if negative else None)
            peak = float(match[3])
            if (not math.isfinite(peak) or peak < 0 or int(match[2]) != (12 if negative else 0)
                    or (peak == 0) != (negative or state == "empty")):
                raise ValueError("Unexpected Kontakt signal or block status")
            footer = "Export #1 timeout [" + faults[0].get("instance")[-4:] + "]" if negative else "(Rust)"
            if "footer=" + footer not in log.splitlines():
                raise ValueError("Wrong export warning")
            row = ET.SubElement(report, "run", entry=entry, state=state,
                                failed_blocks=match[2], peak=match[3], footer=footer)
            row.extend(faults)
    if report.get("module_sha256") != digest(binary) or report.get("worker_sha256") != digest(worker):
        raise ValueError("Candidate changed during test")
    ET.indent(report)
    with (directory / "export-r01-host.xml").open("xb") as out:
        ET.ElementTree(report).write(out, encoding="utf-8", xml_declaration=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--kontakt-binary", type=Path, help="Local wrapper instrument binary for the lab Kontakt matrix")
    args = parser.parse_args()
    if args.kontakt_binary:
        kontakt(args.directory.resolve(), args.kontakt_binary.resolve(strict=True))
    else:
        check(args.directory.resolve())
