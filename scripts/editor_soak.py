"""Offscreen editor soak. Run from repository root with a trusted local inventory."""
import argparse
from datetime import date
import hashlib
import os
from pathlib import Path
import re
from statistics import median
import subprocess
import xml.etree.ElementTree as ET

import plugin_matrix as matrix
from gui_batch import idle_checks
from release_check import NAMES
from bundle_install import payload_manifest

LIMITS = dict(gdi=2, user=2, handles=8, private=8 * 1024 * 1024)
SAMPLE = re.compile(r"sample=(\d+) pid=(\d+) gdi=(\d+) user=(\d+) handles=(\d+) private=(\d+)")


def summarize(log, cycles, mode):
    expected = list(range(cycles))
    marker = "parameter_cycle" if mode == "parameters" else "compact_cycle"
    if list(map(int, re.findall(rf"^{marker}=(\d+) ", log, re.M))) != expected:
        raise ValueError("Incomplete editor lifecycle")
    if mode == "fixture":
        for key in ("worker_capture_released=ok", "removed_capture_released=ok",
                    "hidden_queue_responsive=ok", "worker_changed="):
            if log.count(key) != cycles:
                raise ValueError("Missing " + key)
    if mode == "native" and log.count("visible_child=") != 2 * cycles:
        raise ValueError("Incomplete native editor visibility checks")
    samples = {}
    for match in SAMPLE.finditer(log):
        index, pid, *values = map(int, match.groups())
        rows = samples.setdefault(pid, [])
        if index != len(rows) or not values[2] or not values[3]:
            raise ValueError("Invalid resource sample")
        rows.append(values)
    if 0 not in samples or len(samples) != (2 if mode == "native" else 1):
        raise ValueError("Missing host or unexpected worker lifecycle")
    result = ET.Element("case", mode=mode, status="pass")
    if mode == "native":
        counts = idle_checks(log, cycles)
        if not all(counts):
            raise ValueError("Unconfirmed worker input queue")
        result.set("idle_checks", str(len(counts)))
        result.set("idle_responses", str(sum(counts)))
    ui = re.findall(r"^host_ui=(\d+) windows=(\d+) modules=([a-z0-9,]*)\r?$", log, re.M)
    if [int(row[0]) for row in ui] != expected:
        raise ValueError("Missing host UI samples")
    for pid, rows in samples.items():
        if len(rows) != cycles:
            raise ValueError("Missing resource samples")
        process = ET.SubElement(result, "process", role="worker" if pid else "host")
        if not pid:
            process.set("ui_changes", "|".join(":".join(row) for i, row in enumerate(ui)
                                              if not i or row[1:] != ui[i-1][1:]))
        for key, values in zip(LIMITS, zip(*rows), strict=True):
            start, end = median(values[4:7]), median(values[-3:])
            counter = ET.SubElement(process, key, start=str(start), end=str(end), peak=str(max(values)))
            if end - start > LIMITS[key]:
                result.set("status", "growth")
            # Keep early transitions for diagnosis, including before the first
            # median. A later jump still fails the original growth gate.
            if end - start > LIMITS[key] or (not pid and "|" in process.get("ui_changes", "")):
                counter.set("samples", ",".join(map(str, values)))
    return result


def run(probe, cycles, item, *, native_fixture=False):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("FL_PROBE_", "FL_FIXTURE_", "FL_WRAPPER_"))}
    env.update(FL_PROBE_COMPACT="1", FL_PROBE_WAIT_JOB="1", FL_PROBE_DPI="1")
    if item is None:
        target = Path("dist/FL Wrapper Test Effect.vst3/Contents/x86_64-win/FL Wrapper Test Effect.vst3")
        env.update(FL_FIXTURE_QUEUE="1", FL_WRAPPER_PLUGIN=str(target.resolve(strict=True)),
                   FL_WRAPPER_CLASS_ID="53544c4610540201a174824101000002")
        mode, fx = "fixture", True
        if native_fixture:
            env["FL_PROBE_NATIVE_GUI"] = "1"
            mode = "native"
    else:
        env.update(FL_PROBE_NATIVE_GUI="1", FL_WRAPPER_PLUGIN=item["target"],
                   FL_WRAPPER_CLASS_ID=item["cid"])
        mode = "native"
        fx = item["kind"] == "effect"
    name = NAMES[int(fx)]
    dll = (Path("dist") / name / "Contents/x86_64-win" / name).resolve(strict=True)
    code, log = matrix.invoke([str(probe), str(dll), "--stress-cycles", str(cycles)],
                              env, cycles * 5 + 60)
    if code:
        print(log[-600:])
        raise ValueError(f"Probe exit {code}")
    if item is not None and "parameter_cycle=" in log:
        mode = "parameters"
    return summarize(log, cycles, mode)


def select(path, names):
    from wrapper_batch import fingerprint, validate_checkpoint
    audio = ET.parse(path).getroot()
    items = [{k: v for k, v in p.attrib.items() if k != "outcome"} for p in audio]
    attrs = dict(version="2", timeout=audio.attrib["timeout"], rate="48000", block="128",
                 fingerprint=fingerprint(items))
    validate_checkpoint(audio, attrs, items)
    installed = Path(os.environ["LOCALAPPDATA"]) / "Programs/Common/VST3"
    if payload_manifest(installed, NAMES) != payload_manifest("dist", NAMES):
        raise ValueError("Installed modules differ from dist")
    for name in names:
        matches = [p for p in items if p["name"] == name]
        if len(matches) != 1:
            raise ValueError(f"Missing or ambiguous plugin name: {name}")
        yield matches[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe", type=Path, default=Path("target/release/fl-ui-probe.exe"))
    parser.add_argument("--cycles", type=int, default=16)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--inventory", type=Path)
    parser.add_argument("--plugin", action="append", default=[])
    parser.add_argument("--native-fixture", action="store_true",
                        help="Also test the native editor path with one stable fixture worker")
    args = parser.parse_args()
    if args.report.exists() or not 12 <= args.cycles <= 1000:
        parser.error("Choose an unused output path and 12..1000 cycles")
    if bool(args.inventory) != bool(args.plugin) or len(set(args.plugin)) != len(args.plugin):
        parser.error("Supply --inventory with unique --plugin names, or neither for the fixture")
    cases = [("fixture", None)]
    if args.native_fixture:
        cases.append(("fixture-native", None))
    if args.inventory:
        cases.extend((item["name"], item) for item in select(args.inventory, args.plugin))
    setup = Path("releases/FL-Rust-Wrapper-Setup.exe")
    root = ET.Element("editor_soak", date=date.today().isoformat(), cycles=str(args.cycles),
                      setup_sha256=hashlib.sha256(setup.read_bytes()).hexdigest(),
                      probe_sha256=hashlib.sha256(args.probe.read_bytes()).hexdigest())
    failures = 0
    for name, item in cases:
        try:
            case = run(args.probe, args.cycles, item, native_fixture=item is None and name == "fixture-native")
        except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
            print(exc)
            case = ET.Element("case", status="error")
        case.set("name", name)
        root.append(case)
        failures += case.get("status") != "pass"
        print(name, case.get("status"), flush=True)
    ET.indent(root)
    with args.report.open("xb") as stream:
        ET.ElementTree(root).write(stream, encoding="utf-8", xml_declaration=True)
    if failures:
        raise SystemExit(f"{failures} editor checks failed")


if __name__ == "__main__":
    main()
