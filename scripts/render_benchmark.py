"""Local FL integration test. Only use with FL closed and the two lab projects."""
import hashlib
import os
from pathlib import Path
import subprocess as sp
import time
import xml.etree.ElementTree as ET
import wave
import array

root = Path("target/render-final").resolve()
report = Path("evidence/render-final.xml")
projects = Path("target/fl-agent-runtime/live-check/test-profile/pdc-live-test").resolve()
exe = Path("C:/Program Files/Image-Line/FL Studio 2026/FL64.exe")
xml = ET.Element("render", host="FL64", os_cache="uncontrolled")
flags = getattr(sp, "CREATE_NO_WINDOW", 0)


def check_inputs(vst_root):
    required = [exe, projects/"fl-kontakt-native-baseline.flp", projects/"fl-kontakt-state-test.flp"]
    for name in ("FL Wrapper Test.vst3", "FL Wrapper Test Effect.vst3", "FL Rust Wrapper.vst3"):
        folder = vst_root/name/"Contents/x86_64-win"
        required.append(folder/name)
        if name == "FL Rust Wrapper.vst3":
            required.append(folder/"fl-wrapper-worker.exe")
    missing = [str(path) for path in required if not path.is_file()]
    if missing:
        raise FileNotFoundError("Missing FL benchmark inputs:\n" + "\n".join(missing))


def check_idle():
    if b'"fl64.exe"' in sp.check_output(["tasklist.exe","/fo","csv","/nh"],
                                         creationflags=flags, timeout=10).lower():
        raise RuntimeError("FL Studio already running")


def render(i, mode):
    check_idle()
    folder = root/str(i)
    folder.mkdir()
    name = "fl-kontakt-" + ("native-baseline" if mode == "native" else "state-test")
    wav = folder/(name+".wav")
    trace = folder/"trace.log"
    env = dict(os.environ, FL_WRAPPER_TRACE=str(trace))
    start = time.perf_counter()
    with sp.Popen([exe,"/R","/Ewav","/O"+str(folder),projects/(name+".flp")],
                  env=env, creationflags=flags) as p:
        first = None
        while p.poll() is None:
            elapsed = time.perf_counter()-start
            if first is None and wav.exists():
                first = elapsed
            if elapsed > 90:
                p.kill()
                raise TimeoutError(name)
            time.sleep(.02)
        end = time.perf_counter()-start
        if p.returncode or not wav.exists():
            raise RuntimeError((name,p.returncode,list(folder.iterdir())))
    with wave.open(str(wav)) as w:
        data = w.readframes(w.getnframes())
        info = dict(rate=str(w.getframerate()),frames=str(w.getnframes()),width=str(w.getsampwidth()))
        if w.getsampwidth()==2:
            samples = array.array("h",data)
            info["rms"] = str(round((sum(x*x for x in samples)/len(samples))**.5/32768,6))
    row = ET.SubElement(xml,"run",mode=mode, index=str(i),seconds=f"{end:.3f}",
                        first_file_s=str(round(first,3) if first else None),
                        pcm_sha256=hashlib.sha256(data).hexdigest(), **info)
    print(row.attrib,flush=True)
    ET.indent(xml)
    ET.ElementTree(xml).write(report,encoding="utf-8")


def pcm(folder, row):
    files = list((folder/row.get("index")).glob("*.wav"))
    if len(files) != 1:
        raise ValueError(files)
    # NTFS timestamps on a freshly created WAV. first_file_s is polled at ~20 ms.
    # This window includes FL shutdown and does not isolate a DLL unload.
    stat = files[0].stat()
    write = stat.st_mtime - stat.st_birthtime
    first = row.get("first_file_s")
    if first != "None" and write >= 0:
        tail = float(row.get("seconds")) - float(first) - write
        row.set("wav_write_s", f"{write:.3f}")
        row.set("post_write_approx_s", f"{tail:.3f}")
    with wave.open(str(files[0])) as w:
        if (w.getnchannels(), w.getframerate(), w.getsampwidth(), w.getnframes()) != (2,44100,2,75797):
            raise ValueError(w.getparams())
        data = w.readframes(w.getnframes())
        if len(data) != 75797*4 or hashlib.sha256(data).hexdigest() != row.get("pcm_sha256"):
            raise ValueError("Missing or modified audio")
        return array.array("h", data)


def validate(report, folder):
    import re
    tree = ET.parse(report)
    rows = tree.findall("run")
    if len(rows) != 6 or {r.get("index") for r in rows} != set("012345"):
        raise ValueError("Expected six independent FL exports")
    native = {r.get("pcm_sha256") for r in tree.findall("run[@mode='native']")}
    wrapped = tree.findall("run[@mode='rust']")
    references = [pcm(folder, r) for r in tree.findall("run[@mode='native']")]
    if not references or max(map(abs,references[0])) == 0:
        raise ValueError("Missing or silent reference")
    for row in wrapped:
        audio = pcm(folder, row)
        delta = [abs(a-b) for a,b in zip(audio,references[0],strict=True)]
        row.set("max_abs_lsb",str(max(delta)))
        row.set("rms_error_lsb",f"{(sum(d*d for d in delta)/len(delta))**.5:.6f}")
        trace = (folder/row.get("index")/"trace.log").read_text()
        blocks = max(map(int, re.findall(r"audio_blocks processed=(\d+)", trace)), default=0)
        row.set("processed", str(blocks))
        row.set("ready", str("load_ready" in trace and "offline_ready" in trace and "offline_failed" not in trace))
        row.set("wait_ms", ",".join(re.findall(r"offline_ready wait_ms=(\d+)", trace)))
        row.set("invalid",str(max(map(int,re.findall(r"invalid=(\d+)",trace)),default=-1)))
        row.set("matches_native", str(len(native)==1 and row.get("pcm_sha256") in native))
    tree.getroot().set("exact",str(all(r.get("matches_native")=="True" for r in wrapped) and len(wrapped)==3))
    tree.getroot().set("tolerance_lsb","1")
    ok = len(native)==1 and len(wrapped)==3 and len(tree.findall("run[@mode='native']"))==3 and all(
        r.get("ready")=="True" and int(r.get("processed"))>0 and r.get("invalid")=="0" and int(r.get("max_abs_lsb"))<=1
        for r in wrapped)
    tree.getroot().set("comparable",str(ok))
    tree.write(report,encoding="utf-8")
    if not ok:
        raise SystemExit("Render comparison rejected: inspect trace and PCM before interpreting durations.")


def main():
    check_idle()
    import winreg
    check_inputs(Path(os.environ["LOCALAPPDATA"])/"Programs/Common/VST3")
    if report.exists():
        raise FileExistsError(report)
    profile = Path(os.environ["LOCALAPPDATA"])/"FLWrapperTest/sessions/d43ce8cc23334b4491ba55d80ad45332/userdata"
    if not (profile/"FL Studio/Presets/Plugin database/Installed/.Plugins.ini").is_file():
        raise RuntimeError(profile)
    root.mkdir()
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Image-Line\Shared\Paths", 0,
                        winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
        name = "Shared data"
        previous, kind = winreg.QueryValueEx(key,name)
        if Path(previous) != Path.home()/"Documents/Image-Line":
            raise RuntimeError(previous)
        temp = str(profile) + "\\"
        try:
            winreg.SetValueEx(key,name,0,kind,temp)
            series()
        finally:
            if winreg.QueryValueEx(key,name)[0] == temp:
                winreg.SetValueEx(key,name,0,kind,previous)


def series():
    for i, mode in enumerate(["native","rust","rust","native","native","rust"]):
        render(i,mode)

def audit_stream(folder, report, baseline_folder, baseline_report):
    """Recheck six separate FL runs against the saved native PCM."""
    import re
    tree = ET.parse(report)
    native = pcm(baseline_folder, ET.parse(baseline_report).find("run[@mode='native']"))
    rows = tree.findall("run")
    if len(rows) != 6 or len({r.get("index") for r in rows}) != 6:
        raise ValueError("need six independent exports")
    for row in rows:
        trace = (folder/row.get("index")/"trace.log").read_text()
        ms, count = re.findall(r"offline_stream ms=(\d+) bytes=(\d+) settled=true",trace)[0]
        if "offline_failed" in trace or re.findall(r"offline_ready .*fast=(\w+)",trace) != ["false"]:
            raise ValueError("unexpected offline mode or failure")
        signal = pcm(folder,row)
        error = max(abs(a-b) for a,b in zip(native,signal,strict=True))
        if error > 1 or hashlib.sha256(signal.tobytes()).hexdigest()!=row.get("pcm_sha256"):
            raise ValueError(row.attrib)
        row.attrib.update(effective_fast="false",settle_ms=ms,read_bytes=count,max_lsb=str(error))
    if len({r.get("pcm_sha256") for r in rows}) != 1:
        raise ValueError("non-repeatable PCM")
    tree.write(report)


if __name__ == "__main__":
    main()
    validate(report, root)
