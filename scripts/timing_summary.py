"""Compare matched FL export milestones, never infer native load from WAV creation."""
from pathlib import Path
import re
from statistics import median
import xml.etree.ElementTree as ET
import batch_timing


def phases(previous, created, written, following, ready=None):
    if not previous <= created <= written <= following:
        raise ValueError("Invalid file chronology")
    result = dict(to_export_end=written-previous, transition=following-written,
                  cycle=following-previous)
    if ready is not None:
        if not created <= ready <= written:
            raise ValueError("Offline readiness outside export")
        result.update(to_offline_ready=ready-previous, after_ready=written-ready)
    return result


def summarize(report, folder):
    batch_timing.validate(report, folder)
    batch = ET.parse(report).getroot()
    stamps = [int(x)/1e6 for x in re.findall(
        r"unix_us=(\d+).*? offline_ready wait_ms=", (folder/"trace.log").read_text())]
    rows = batch.findall("run")
    if len(stamps) != sum(r.get("mode") == "rust" for r in rows):
        raise ValueError("Missing or duplicate readiness")
    stats = [(folder/"outputs"/f"{i:02}.wav").stat() for i in range(len(rows))]
    root = ET.Element("timings", pid=batch.get("pid"), unit="seconds",
                      os_cache="uncontrolled", host="FL64", plugin="Kontakt 8",
                      start="previous control WAV last write",
                      end="next control WAV creation", native_ready="unobserved")
    for mode in ("native", "rust"):
        group = ET.SubElement(root, "mode", name=mode)
        samples = []
        for i, row in enumerate(rows):
            if row.get("mode") != mode:
                continue
            def birth(s):
                return getattr(s, "st_birthtime", s.st_ctime)
            values = phases(stats[i-1].st_mtime, birth(stats[i]), stats[i].st_mtime,
                            birth(stats[i+1]), stamps.pop(0) if mode == "rust" else None)
            if abs(values["cycle"] - float(row.get("cycle_s"))) > .0002:
                raise ValueError("Changed WAV timestamps")
            samples.append(values)
            ET.SubElement(group, "run", index=str(i),
                          **{k:f"{v:.4f}" for k,v in values.items()})
        for label, subset in [("all", samples), ("repeat", samples[1:])]:
            ET.SubElement(group, "median", scope=label, count=str(len(subset)),
                          **{k:f"{median(s[k] for s in subset):.4f}" for k in samples[0]})
    ET.indent(root)
    return ET.ElementTree(root)


if __name__ == "__main__":
    summarize(Path("evidence/batch-timing.xml"), Path("target/batch-timing")).write(
        "evidence/timing-summary.xml", encoding="utf-8", xml_declaration=True)
