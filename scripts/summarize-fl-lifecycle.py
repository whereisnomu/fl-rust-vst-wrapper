"""Summarize opt-in VST lifecycle traces. Durations cover callbacks, not FL UI."""
import argparse
import re
import sys
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path

SHELL = re.compile(
    r"^unix_us=(\d+) pid=(\d+) module=(.*?) instance=(\d+) phase=(\w+)$"
)
ENGINE = re.compile(
    r"^unix_us=(\d+) pid=(\d+) trace=(\d+) elapsed_ms=([\d.]+) (.*)$"
)


def duration(parent, name, start, end):
    if start is not None and end is not None and end >= start:
        ET.SubElement(parent, "duration", name=name, ms=f"{(end-start)/1000:.3f}")


def summarize(shell_lines, engine_lines):
    root = ET.Element("fl-lifecycle", version="1", unit="microseconds")
    ET.SubElement(root, "scope").text = (
        "Instrumented callback intervals only. File I/O affects timing. "
        "These values do not measure FL UI responsiveness or total host load time."
    )
    shells = defaultdict(list)
    unmatched = 0
    for line in shell_lines:
        match = SHELL.match(line.strip())
        if not match:
            unmatched += bool(line.strip())
            continue
        stamp, pid, module, instance, phase = match.groups()
        shells[(pid, module, instance)].append((phase, int(stamp)))
    shell_root = ET.SubElement(root, "shell", unparsed=str(unmatched))
    for (pid, module, instance), events in shells.items():
        item = ET.SubElement(shell_root, "instance", pid=pid, module=module, id=instance)
        pending = {}
        pairs = {
            "new_ready": ("new_enter", "construction"),
            "initialize_return": ("initialize_enter", "initialize"),
            "terminate_return": ("terminate_enter", "terminate"),
            "trace_released": ("drop_enter", "field_drop"),
        }
        for phase, stamp in events:
            ET.SubElement(item, "event", phase=phase, unix_us=str(stamp))
            if phase in pairs:
                first, label = pairs[phase]
                duration(item, label, pending.pop(first, None), stamp)
            else:
                pending[phase] = stamp
    engines = defaultdict(list)
    unmatched = 0
    for line in engine_lines:
        match = ENGINE.match(line.strip())
        if not match:
            unmatched += bool(line.strip())
            continue
        stamp, pid, trace, _, message = match.groups()
        engines[(pid, trace)].append((message, int(stamp)))
    engine_root = ET.SubElement(root, "engine", unparsed=str(unmatched))
    for (pid, trace), events in engines.items():
        item = ET.SubElement(engine_root, "trace", pid=pid, id=trace)
        load_start = None
        stops = {}
        for message, stamp in events:
            if message == "load_started":
                load_start = stamp
            elif message.startswith("load_ready "):
                duration(item, "load_ready", load_start, stamp)
                load_start = None
            elif message.startswith(("stop_requested ", "worker_stopped ")):
                kind, _, worker = message.partition(" pid=")
                if kind == "stop_requested":
                    stops[worker] = stamp
                else:
                    duration(item, "worker_stop", stops.pop(worker, None), stamp)
        item.set("unfinished_load", str(load_start is not None).lower())
        item.set("unfinished_stops", str(len(stops)))
    return root


def self_test():
    root = summarize(
        ["unix_us=1000 pid=1 module=Test Plugin instance=2 phase=new_enter",
         "unix_us=1250 pid=1 module=Test Plugin instance=2 phase=new_ready",
         "unix_us=2000 pid=1 module=Test Plugin instance=2 phase=drop_enter",
         "unix_us=3000 pid=1 module=Test Plugin instance=2 phase=trace_released"],
        ["unix_us=1000 pid=1 trace=7 elapsed_ms=0.000 load_started",
         "unix_us=4000 pid=1 trace=7 elapsed_ms=3.000 load_ready pid=9",
         "unix_us=5000 pid=1 trace=7 elapsed_ms=4.000 stop_requested pid=9",
         "unix_us=7000 pid=1 trace=7 elapsed_ms=6.000 worker_stopped pid=9"],
    )
    values = {e.get("name"): e.get("ms") for e in root.iter("duration")}
    assert values == {"construction": "0.250", "field_drop": "1.000",
                      "load_ready": "3.000", "worker_stop": "2.000"}, values


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shell", type=Path)
    parser.add_argument("--engine", type=Path)
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return
    if not args.shell:
        parser.error("--shell is required")
    shell = args.shell.read_text(encoding="utf-8").splitlines()
    engine = args.engine.read_text(encoding="utf-8").splitlines() if args.engine else []
    root = summarize(shell, engine)
    if not list(root.iter("instance")):
        parser.error("no shell lifecycle records found")
    ET.indent(root)
    sys.stdout.buffer.write(ET.tostring(root, encoding="utf-8", xml_declaration=True))


if __name__ == "__main__":
    main()
