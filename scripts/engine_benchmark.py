"""Run in the release build from the repository root. No DAW or editor."""
from datetime import datetime
from pathlib import Path
import re
from statistics import median
import subprocess
import xml.etree.ElementTree as ET


def sample(path):
    run = subprocess.run(["target/release/fl-lifecycle.exe", path], timeout=70,
                         creationflags=subprocess.CREATE_NO_WINDOW,
                         capture_output=True, text=True, check=True)
    data = dict(re.findall(r"(\w+)=(\S+)", run.stdout))
    if data["status"] != "Running" or data["stopped"] != "true":
        raise RuntimeError(run.stdout)
    values = {k: float(data[k]) for k in (
        "engine_load_ms", "latency_frames", "drop_return_ms", "background_stop_ms")}
    signal = data["first_signal_wall_ms"]
    if signal != "None":
        values["first_signal_ms"] = float(signal.removeprefix("Some(").removesuffix(")"))
    elif path.stem != "Kontakt 8":
        raise RuntimeError(run.stdout)
    line = next(s for s in run.stdout.splitlines() if s.startswith("metrics=inner_before_stop "))
    if "memory_ok=true" not in line:
        raise RuntimeError(line)
    values["worker_mib"] = int(re.search(r" working_set_bytes=(\d+)", line)[1]) / 2**20
    return {k: str(round(v, 3)) for k, v in values.items()}


def main():
    xml = ET.Element("engine", date=datetime.now().astimezone().isoformat(),
                     os_cache="uncontrolled", rate="48000", block="128",
                     process="fresh per run", editor="closed", kontakt="empty")
    for name in ("Kontakt 8", "Odin III", "kiloHearts/kHs Gain"):
        path = Path("C:/Program Files/Common Files/VST3", name + ".vst3")
        group = ET.SubElement(xml, "plugin", name=path.stem)
        for i in range(5):
            row = sample(path)
            print(name, i, row, flush=True)
            ET.SubElement(group, "run", row, index=str(i))
        repeats = group[1:]
        fields = set.intersection(*(set(r.keys()) for r in repeats)) - {"index"}
        ET.SubElement(group, "repeat_median", {
            k: str(round(median(float(r.get(k)) for r in repeats), 3)) for k in sorted(fields)})
    ET.indent(xml)
    ET.ElementTree(xml).write("evidence/engine-benchmark.xml", encoding="utf-8", xml_declaration=True)


if __name__ == "__main__":
    main()
