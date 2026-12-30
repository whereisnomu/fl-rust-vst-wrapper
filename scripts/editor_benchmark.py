"""Summarize captured FL startup traces. Editor completion is not first paint."""
import hashlib
from pathlib import Path
import re
from statistics import median
import wave
import xml.etree.ElementTree as ET


def measure():
    root = ET.Element("startup", host="FL64", unit="ms", os_cache="uncontrolled",
                      metric="controller start to worker editor ack")
    for mode in ("before", "after", "immediate"):
        group = ET.SubElement(root,"series",mode=mode)
        for i in range(3):
            log = Path(f"target/editor-{mode}/{i}/trace.log").read_text()
            def events(event):
                return [float(s) for s in re.findall(r"elapsed_ms=([\d.]+) "+event, log)]
            opened, = events("editor_opened")
            ready = events("load_ready")
            assert len(ready)==2 and "editor_failed" not in log and log.count("control_stopped")==2
            row = ET.SubElement(group,"run",opened=str(opened),later_ready=str(max(ready)),
                                gap=f"{opened-max(ready):.3f}")
            if mode!="before":
                request, = events("embed_requested")
                row.set("request",str(request))
        for key in ["opened","gap"]:
            group.set("median_"+key,str(median(float(r.get(key)) for r in group)))
        print(group.attrib)
    ref = ET.parse("evidence/exact-fl.xml").find(".//project").get("pcm_sha256")
    folder = Path("target/exact-guard")
    log = (folder/"trace.log").read_text()
    assert log.count("fast=true")==8 and "offline_failed" not in log
    group = ET.SubElement(root,"default_export",expected_sha256=ref)
    for i in range(4):
        path = folder/"outputs"/f"{i:02}.wav"
        with wave.open(str(path)) as w:
            assert hashlib.sha256(w.readframes(w.getnframes())).hexdigest()==ref
        stat = path.stat()
        ET.SubElement(group,"match",index=str(i),write_ms=f"{(stat.st_mtime-getattr(stat,'st_birthtime',stat.st_ctime))*1000:.3f}")
    ET.indent(root)
    return ET.ElementTree(root)


if __name__=="__main__":
    measure().write("evidence/editor-speed.xml",encoding="utf-8")
