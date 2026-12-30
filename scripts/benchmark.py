"""Run from repository root after a release build. Windows x64."""
from datetime import datetime
from pathlib import Path
import re
from statistics import median
import subprocess
import xml.etree.ElementTree as ET


def measure(path, args, fields):
    run = subprocess.run(["target/release/fl-probe.exe", path, *args], timeout=30,
                         capture_output=True, text=True, creationflags=subprocess.CREATE_NO_WINDOW)
    if run.returncode:
        raise RuntimeError(run.stdout + run.stderr)
    metrics = dict(re.findall(r"(\w+)=(-?[\d.]+)", run.stdout))
    if "--scan-bench" not in args and ("final_status=Stopped" not in run.stdout
            or float(metrics["first_signal_wall_ms"]) < 0 or float(metrics["peak"]) <= .001):
        raise RuntimeError(run.stdout)
    return {key: metrics[key] for key in fields.split()}


def main():
    xml = ET.Element("benchmark", date=datetime.now().astimezone().isoformat(),
                     host="fl-probe", os_cache="uncontrolled", rate="48000", block="128")
    base = Path("C:/Program Files/Common Files/VST3")
    for path, effect in [(base/"kiloHearts/kHs Gain.vst3", True), (base/"Odin III.vst3", False)]:
        plugin = ET.SubElement(xml, "plugin", name=path.stem)
        wrapper = Path("dist/FL Rust Wrapper" + (" Effect" if effect else "") + ".vst3").resolve()
        modes = ["direct", "wrapped"]
        groups = {name: ET.SubElement(plugin, name) for name in modes + ["discovery"]}
        for i in range(7):
            for mode in modes:
                args = ["--block128"] + (["--effect"] if effect else [])
                if mode == "wrapped":
                    args += ["--wrapped", wrapper]
                values = measure(path, args, "load_ms first_signal_wall_ms latency_frames peak "
                                 "non_processed_callbacks drop_return_ms stopped_ms")
                ET.SubElement(groups[mode], "run", values, index=str(i))
            modes.reverse()
            values = measure(path, ["--scan-bench"], "scan_miss_ms scan_hit_ms")
            ET.SubElement(groups["discovery"], "run", values, index=str(i))
        for mode, group in groups.items():
            summary = {k: str(round(median(float(r.get(k)) for r in group[1:]), 6))
                       for k in group[0].keys() if k != "index"}
            ET.SubElement(group, "repeat_median", summary)
            print(path.stem, mode, group[0].get("first_signal_wall_ms"), summary, flush=True)
    ET.indent(xml)
    ET.ElementTree(xml).write("evidence/benchmark.xml", encoding="utf-8", xml_declaration=True)


if __name__ == "__main__":
    main()
