"""Verify three captured FL /R /F series, each using four identical menu-empty projects."""
import array
import hashlib
from pathlib import Path
import re
from statistics import median
import wave
import xml.etree.ElementTree as ET


def summarize():
    source = Path("target/menu-empty.flp").read_bytes()
    root = ET.Element("fl_batch", source_sha256=hashlib.sha256(source).hexdigest(),
                      plugins="Odin III + kHs Gain", os_cache="uncontrolled",
                      metric="earlier and later load_ready relative to each supervisor start, not GUI")
    for mode in ("base", "series", "fast"):
        folder = Path("target/menu-" + mode)
        log = (folder/"trace.log").read_text()
        assert "offline_failed" not in log and not re.search(r"invalid=[1-9]", log)
        assert log.count("offline_ready") == 8
        ready = {int(pid) for pid in re.findall(r"prime_ready pid=(\d+)", log)}
        early = [(float(ms), int(pid)) for ms, pid in
                 re.findall(r"elapsed_ms=([\d.]+) load_ready pid=(\d+)", log)
                 if float(ms) < 400]
        assert len(early) == 8, early
        hits = [pid for _, pid in early if pid in ready]
        assert len(set(hits)) == (0 if mode == "base" else 3)
        group = ET.SubElement(root, "group", mode=mode, hits=str(log.count("prime_hit")),
                              project_hits=str(len(hits)), fast=str(mode == "fast"))
        for i in range(4):
            assert (folder/"inputs"/f"{i:02}.flp").read_bytes() == source
            a, b = sorted(early[i*2:i*2+2])
            path = folder/"outputs"/f"{i:02}.wav"
            stat = path.stat()
            with wave.open(str(path)) as w:
                assert w.getsampwidth() == 2 and w.getnchannels() == 2
                buf = w.readframes(w.getnframes())
                samples = array.array("h",buf)
                assert len(samples) == 2*w.getnframes() and max(map(abs,samples)) > 0
                rms = (sum(x*x for x in samples)/len(samples))**0.5/32768
                ET.SubElement(group,"project",index=str(i),first_ms=str(a[0]),second_ms=str(b[0]),
                              first_pid=str(a[1]),primed=str(a[1] in ready),
                              rms=f"{rms:.7f}",frames=str(w.getnframes()),
                              pcm_sha256=hashlib.sha256(buf).hexdigest(),
                              write_s=f"{stat.st_mtime-getattr(stat,'st_birthtime',stat.st_ctime):.4f}")
        for key in ("first_ms","second_ms","write_s","rms"):
            group.set(key, str(median(float(r.get(key)) for r in group[1:])))
        print(group.attrib)
    ET.indent(root)
    return ET.ElementTree(root)


def deterministic():
    source = Path("target/menu-deterministic.flp").read_bytes()
    root = ET.Element("fl_batch", source_sha256=hashlib.sha256(source).hexdigest(),
                      plugins="FL Wrapper Test + kHs Gain", prewarm="kHs Gain")
    hashes = set()
    for mode in ("base", "fast"):
        folder = Path("target/exact-" + mode)
        log = (folder/"trace.log").read_text()
        assert "offline_failed" not in log and not re.search(r"invalid=[1-9]",log)
        assert log.count("offline_ready") == 8
        group = ET.SubElement(root,"group",mode=mode,hits=str(log.count("prime_hit")))
        for i in range(4):
            assert (folder/"inputs"/f"{i:02}.flp").read_bytes()==source
            path = folder/"outputs"/f"{i:02}.wav"
            stat = path.stat()
            with wave.open(str(path)) as w:
                assert (w.getsampwidth(),w.getnchannels(),w.getframerate(),w.getnframes())==(2,2,44100,75797)
                buf = w.readframes(w.getnframes())
                samples = array.array("h",buf)
                peak = max(map(abs,samples))
                assert len(samples)==151594 and peak>0
                digest = hashlib.sha256(buf).hexdigest()
                hashes.add(digest)
                ET.SubElement(group,"project",index=str(i),peak=str(peak),pcm_sha256=digest,
                              write_s=f"{stat.st_mtime-getattr(stat,'st_birthtime',stat.st_ctime):.4f}")
        group.set("median_write_s",str(median(float(r.get("write_s")) for r in group)))
        print(group.attrib)
    root.set("exact",str(len(hashes)==1))
    ET.indent(root)
    return ET.ElementTree(root)


if __name__ == "__main__":
    summarize().write("evidence/menu-warm.xml", encoding="utf-8")
    deterministic().write("evidence/exact-fl.xml", encoding="utf-8")
