"""Run from repo root with lab fixtures staged and FL closed."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import time
import wave
import xml.etree.ElementTree as ET

import render_benchmark as lab


def batch():
    src, dst = lab.root/"inputs", lab.root/"outputs"
    src.mkdir()
    dst.mkdir()
    files = {"tone": lab.projects.parent/"test-tone-project.flp",
             "native": lab.projects/"fl-kontakt-native-baseline.flp",
             "rust": lab.projects/"fl-kontakt-state-test.flp"}
    modes = ["tone"]
    for mode in ("native", "rust", "rust", "native", "native", "rust"):
        modes.extend([mode, "tone"])
    for i, mode in enumerate(modes):
        shutil.copyfile(files[mode], src/f"{i:02}.flp")
    env = dict(os.environ, FL_WRAPPER_TRACE=str(lab.root/"trace.log"))
    start = time.time()
    with subprocess.Popen([lab.exe, "/R", "/Ewav", "/F"+str(src), "/O"+str(dst)],
                          creationflags=subprocess.CREATE_NO_WINDOW, env=env) as proc:
        try:
            code = proc.wait(timeout=300)
        except subprocess.TimeoutExpired:
            proc.kill()
            raise
    if code:
        raise RuntimeError(code)
    root = ET.Element("batch", pid=str(proc.pid), os_cache="uncontrolled")
    previous = start
    for i, mode in enumerate(modes):
        path = dst/f"{i:02}.wav"
        stat = path.stat()
        created = getattr(stat, "st_birthtime", stat.st_ctime)
        if created < previous - .01:
            raise RuntimeError("Unexpected export order")
        with wave.open(str(path)) as audio:
            pcm = audio.readframes(audio.getnframes())
            if not any(pcm):
                raise RuntimeError(path)
            ET.SubElement(root, "run", mode=mode, index=str(i),
                          gap_s=f"{created-previous:.4f}",
                          write_s=f"{stat.st_mtime-created:.4f}",
                          frames=str(audio.getnframes()),
                          pcm_sha256=hashlib.sha256(pcm).hexdigest())
        previous = stat.st_mtime
    ET.indent(root)
    ET.ElementTree(root).write(lab.report, encoding="utf-8", xml_declaration=True)


def validate(report, folder):
    import re
    from statistics import median

    tree = ET.parse(report)
    root = tree.getroot()
    rows = root.findall("run")
    expected = ["tone", "native", "tone", "rust", "tone", "rust", "tone",
                "native", "tone", "native", "tone", "rust", "tone"]
    if [r.get("mode") for r in rows] != expected:
        raise ValueError("Unexpected order")
    reference = ET.parse("evidence/render-final.xml")
    if reference.getroot().get("comparable") != "True":
        raise ValueError("Unverified reference")
    trace = (folder/"trace.log").read_text()
    pids = set(re.findall(r"unix_us=\d+ pid=(\d+)", trace))
    waits = re.findall(r"offline_ready wait_ms=(\d+)", trace)
    if pids != {root.get("pid")} or len(waits) != 3 or "offline_failed" in trace:
        raise ValueError("Incomplete batch trace")
    stops = {}
    for stamp, event, pid in re.findall(
            r"unix_us=(\d+).*? (stop_requested|worker_stopped) pid=(\d+)", trace):
        stops.setdefault(pid, {})[event] = int(stamp) / 1e6
    if len(stops) != 3:
        raise ValueError("Missing worker lifetime")
    lifetimes = iter(sorted((r["stop_requested"], r["worker_stopped"]) for r in stops.values()))
    tone = rows[0].get("pcm_sha256")
    for i, row in enumerate(rows):
        mode = row.get("mode")
        hashes = {tone} if mode == "tone" else {
            r.get("pcm_sha256") for r in reference.findall(f"run[@mode='{mode}']")}
        with wave.open(str(folder/"outputs"/f"{i:02}.wav")) as audio:
            digest = hashlib.sha256(audio.readframes(audio.getnframes())).hexdigest()
        if hashes != {digest} or digest != row.get("pcm_sha256"):
            raise ValueError(f"PCM mismatch at {i}")
        if mode == "tone":
            continue
        if mode == "rust":
            request, stopped = next(lifetimes)
            stat = (folder/"outputs"/f"{i+1:02}.wav").stat()
            created = getattr(stat, "st_birthtime", stat.st_ctime)
            row.set("stop_duration_s", f"{stopped-request:.4f}")
            row.set("stop_after_next_start_s", f"{stopped-created:.4f}")
            row.set("offline_wait_ms", waits.pop(0))
        gap = float(rows[i+1].get("gap_s"))
        row.set("to_tone_s", str(gap))
        total = float(row.get("gap_s")) + float(row.get("write_s")) + gap
        row.set("cycle_s", f"{total:.4f}")
    for mode in ("native", "rust"):
        group = [r for r in rows if r.get("mode") == mode]
        print(mode, {k: median(float(r.get(k)) for r in group)
                     for k in ("gap_s", "write_s", "to_tone_s", "cycle_s")})
    root.set("matches_reference", "True")
    tree.write(report, encoding="utf-8", xml_declaration=True)


if __name__ == "__main__":
    lab.root = Path("target/batch-timing").resolve()
    lab.report = Path("evidence/batch-timing.xml")
    lab.series = batch
    lab.main()
    validate(lab.report, lab.root)



