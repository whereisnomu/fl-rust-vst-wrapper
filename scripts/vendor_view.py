"""Exercise a VST3 native editor outside shell policy in a bounded worker job."""
import argparse
from datetime import date
import hashlib
import os
from pathlib import Path
import re
import subprocess
import tempfile
import xml.etree.ElementTree as ET

import plugin_matrix as matrix
from editor_soak import select
from release_check import NAMES


def check(probe, item, dpi):
    worker = (Path("dist") / NAMES[int(item["kind"] == "effect")] /
              "Contents/x86_64-win/fl-wrapper-worker.exe").resolve(strict=True)
    case = ET.Element("case", name=item["name"], dpi=dpi, status="error",
                      worker_sha256=hashlib.sha256(worker.read_bytes()).hexdigest())
    with tempfile.TemporaryDirectory() as tmp:
        trace = Path(tmp) / "editor.log"
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("FL_PROBE_", "FL_FIXTURE_", "FL_WRAPPER_"))}
        env.update(FL_PROBE_WAIT_JOB="1", FL_WRAPPER_WORKER=str(worker),
                   FL_WRAPPER_PLUGIN=item["target"], FL_WRAPPER_CLASS_ID=item["cid"],
                   FL_WRAPPER_TRACE=str(trace))
        if dpi == "per-monitor":
            env["FL_PROBE_DPI"] = "1"
        try:
            code, log = matrix.invoke([str(probe), "--vendor-view"], env, 35)
        except subprocess.TimeoutExpired:
            case.set("status", "timeout")
            return case
        stages = re.findall(r"gui_stage=(\w+)", trace.read_text(errors="replace") if trace.exists() else "")
    if stages:
        case.set("stage", stages[-1])
    counts = re.findall(r"^idle_stage=remove capture=free responsive_windows=(\d+)\r?$", log, re.M)
    if (code == 0 and log.count("visible_child=") == 2 and len(counts) == 2 and all(map(int, counts))
            and re.findall(r"^vendor_cycle=(\d+) ok\r?$", log, re.M) == ["0", "1"]):
        case.attrib.update(status="pass", idle_responses=",".join(counts))
    elif match := re.search(r"^worker_status=(0x[0-9A-F]{8})\r?$", log, re.M):
        case.set("worker_status", match.group(1))
        if int(match.group(1), 16) not in (0, 259):
            case.set("status", "worker-exit")
    return case


def recovery(probe, item):
    wrapper = (Path("dist") / NAMES[1] / "Contents/x86_64-win" / NAMES[1]).resolve(strict=True)
    case = ET.Element("case", name="fixture-recovery", status="error",
                      wrapper_sha256=hashlib.sha256(wrapper.read_bytes()).hexdigest())
    with tempfile.TemporaryDirectory() as tmp:
        trace = Path(tmp) / "editor.log"
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("FL_PROBE_", "FL_FIXTURE_", "FL_WRAPPER_"))}
        env.update(FL_PROBE_WAIT_JOB="1", FL_PROBE_DPI="1", FL_PROBE_COMPACT="1",
                   FL_WRAPPER_PLUGIN=item["target"], FL_WRAPPER_CLASS_ID=item["cid"],
                   FL_PROBE_RECOVERY="1", FL_FIXTURE_FAULT="editor-crash", FL_WRAPPER_TRACE=str(trace))
        try:
            code, log = matrix.invoke([str(probe), str(wrapper)], env, 35)
        except subprocess.TimeoutExpired:
            case.set("status", "timeout")
            return case
        events = trace.read_text(errors="replace") if trace.exists() else ""
    loads = re.findall(r"load_ready pid=(\d+)", events)
    gains = re.findall(r"^recovered_audio gain=([.\d]+) frames=1024\r?$", log, re.M)
    if (not code and len(loads) == len(set(loads)) == 2 and gains == ["0.25", "0.75"]
            and all(events.count(key) == 1 for key in ("worker_failed", "view_recovery_available",
                                                       "embed_requested", "gui_stage=createView"))
            and re.findall(r"^parameter_cycle=(\d+) ", log, re.M) == ["0", "1"]
            and "packaged_editor_probe=ok" in log):
        case.attrib.update(status="pass", workers="2", native_attempts="1",
                           gains=",".join(gains), stereo_frames_per_gain="1024")
    else:
        print(log[-600:])
    return case


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe", type=Path, default=Path("target/release/fl-ui-probe.exe"))
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--inventory", type=Path)
    parser.add_argument("--plugin", action="append", default=[])
    parser.add_argument("--rounds", type=int, default=1, help="Recovery repetitions for the fixture")
    args = parser.parse_args()
    if (args.report.exists() or bool(args.inventory) != bool(args.plugin) or len(set(args.plugin)) != len(args.plugin)
            or not 1 <= args.rounds <= 100 or args.inventory and args.rounds != 1):
        parser.error("Choose an unused path and a trusted inventory with unique names, or neither plugin nor inventory for the fixture")
    items = list(select(args.inventory, args.plugin)) if args.inventory else [
        dict(name="fixture", kind="effect", cid="53544c4610540201a174824101000002",
             target=str(Path("dist/FL Wrapper Test Effect.vst3/Contents/x86_64-win/FL Wrapper Test Effect.vst3").resolve(strict=True)))]
    root = ET.Element("vendor_views", date=date.today().isoformat(),
                      probe_sha256=hashlib.sha256(args.probe.read_bytes()).hexdigest())
    for item in items:
        if item.get("format", "VST3").upper() != "VST3":
            parser.error("Expected VST3")
        for dpi in ("default", "per-monitor"):
            case = check(args.probe, item, dpi)
            print(item["name"], dpi, case.get("status"), case.get("stage"), flush=True)
            root.append(case)
    if not args.inventory:
        for i in range(args.rounds):
            case = recovery(args.probe, items[0])
            print("recovery", i, case.get("status"), flush=True)
            root.append(case)
    ET.indent(root)
    with args.report.open("xb") as stream:
        ET.ElementTree(root).write(stream, encoding="utf-8", xml_declaration=True)
    if any(case.get("status") != "pass" for case in root):
        raise SystemExit("One or more native views failed")


if __name__ == "__main__":
    main()
