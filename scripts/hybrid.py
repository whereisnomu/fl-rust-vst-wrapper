"""Run once with staged fixtures and a temporary lab profile. FL must be closed."""
import array
import hashlib
import os
from pathlib import Path
import re
import sys
import subprocess as sp
import wave
import xml.etree.ElementTree as ET

from recover_native import CID, FX_CID, recover_all
from render_benchmark import exe, check_idle


def main():
    local = Path(os.environ["LOCALAPPDATA"])
    fixtures = local/"Programs/Common/VST3"
    root = Path("target/hybrid-output").resolve()
    report = Path("evidence/hybrid.xml")
    if report.exists():
        raise ValueError("Check fixture paths or existing report")
    root.mkdir(exist_ok=True)
    source = Path("target/half-project/fl-kontakt-state-test.flp").read_bytes()
    for name in ("FL Wrapper Test.vst3", "FL Wrapper Test Effect.vst3"):
        bundle = Path("target/offline-fixtures")/name
        if not (fixtures/name).exists():
            raise ValueError("Stage lab fixtures first")
        def contents(folder):
            return {f.relative_to(folder):hashlib.sha256(f.read_bytes()).digest()
                    for f in folder.rglob("*") if f.is_file()}
        if not bundle.is_dir() or contents(bundle) != contents(fixtures/name):
            raise ValueError("Unexpected fixture contents")
        before = str(fixtures/name).encode()
        if before not in source:
            raise ValueError(name)
    db = local/"FLWrapperTest/menu-originals"
    favourites = [(db/path).read_bytes() for path in ("Odin III.fst","Effects/Fx-Tools/kHs Gain.fst")]
    result = ET.Element("hybrid", gain="0.5", modules_installed="both")
    for mode, key in [("instrument", CID), ("effect", FX_CID)]:
        project = root/(mode+".flp")
        trace = root/(mode+".log")
        data = recover_all(source, favourites, missing=(key,))
        if not project.exists():
            with project.open("xb") as out:
                out.write(data)
        if project.read_bytes() != data or trace.exists() or project.with_suffix(".wav").exists():
            raise ValueError("Unexpected project or existing output")
        if sys.argv[1:] == ["--prepare"]:
            continue
        check_idle()
        with sp.Popen([exe,"/R","/Ewav","/O"+str(root),project],
                      creationflags=sp.CREATE_NO_WINDOW,
                      env=dict(os.environ,FL_WRAPPER_TRACE=str(trace))) as proc:
            try:
                code = proc.wait(timeout=45)
            except sp.TimeoutExpired:
                proc.kill()
                raise
            if code:
                raise RuntimeError(code)
        if not trace.exists() or not project.with_suffix(".wav").exists():
            raise RuntimeError("FL returned without a trace or WAV")
        with wave.open(str(project.with_suffix(".wav"))) as audio:
            if (audio.getnchannels(),audio.getframerate(),audio.getsampwidth(),audio.getnframes()) != (2,44100,2,75797):
                raise ValueError(audio.getparams())
            pcm = audio.readframes(audio.getnframes())
        samples = array.array("h",pcm)
        rms = (sum(x*x for x in samples)/len(samples))**.5/32768
        log = trace.read_text()
        blocks = max(map(int,re.findall(r"audio_blocks processed=(\d+)",log)),default=0)
        print(mode,proc.pid,rms,blocks,flush=True)
        if not (.013 < rms < .016 and blocks and "offline_ready" in log and "offline_failed" not in log):
            raise ValueError("Unexpected level or bridge trace")
        ET.SubElement(result,"run",native=mode,pid=str(proc.pid),rms=str(rms),
                      blocks=str(blocks),pcm_sha256=hashlib.sha256(pcm).hexdigest())
    if sys.argv[1:] == ["--prepare"]:
        return
    ET.indent(result)
    ET.ElementTree(result).write(report,encoding="utf-8")


if __name__ == "__main__":
    if sys.argv[1:] not in ([], ["--prepare"]):
        raise SystemExit("Expected --prepare or no arguments")
    if sys.argv[1:]:
        main()
    else:
        import render_benchmark as lab
        lab.root = Path("target/hybrid-profile").resolve()
        lab.series = main
        lab.main()
