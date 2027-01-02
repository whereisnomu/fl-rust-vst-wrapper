"""Compare pinned TR-808 lab renders in FL Studio."""
import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
import winreg
import xml.etree.ElementTree as ET

from check_fl_session import audio_summary, running
from drum_pair import FL, ROOT, measure, samples
from menu_bridge import CID, NAME, u32, varint
from recover_native import fields, pack, require, unwrap
from roland_pair import digest, last_signal
from tail_effect_fl import bundle, load_script, redirect


NATIVE_CID = bytes.fromhex("7519db54e0c17745806ad183dd44c1bc")
COMPONENT = "a3d7b83c7c9eba3ceaf111695550bf4508164d1044631a319bb38821bb336523"
ALTERNATE_COMPONENT = "af04de1b608af726faf996c118603d61f0d1e28be198ffc573836695e1c6c4a5"
ALTERNATE_PROJECT = "e8a9f5e17f0b072069048e0b4d7199b125f79554a4b3315b17dae12584010cbb"
SOURCE = {
    "stock": ("off-0-1", "051da88638ef120c41a2b3047723c2829df2c884a6a5669df173a3710ccdbf7a"),
    "wrapped": ("off-1-1", "a9b93b2122e46c2aee9f4b3c29c74543194aafd77b2a8d7e10ee9a36f1c51fcd"),
}


def project_event(project, cid, *, version=8):
    require(project[14:22] == b"FLdt" + u32(len(project) - 22), "Unexpected FLP header")
    require(project.count(cid) == 1, "Expected exactly one class match")
    event = project.rindex(b"\x29\x01\xd5", 22, project.index(cid)) + 2
    header = re.match(rb"[\x80-\xff]{0,4}[\x00-\x7f]", project[event + 1:event + 6])
    require(header is not None, "Invalid plugin event size")
    size = sum((byte & 127) << (7 * i) for i, byte in enumerate(header[0]))
    start = event + 1 + len(header[0])
    end = start + size
    require(end <= len(project) and header[0] == varint(size), "Invalid plugin event bounds")
    wrapper = fields(project[start:end], version)
    require(wrapper[52] == cid, "Unexpected plugin class")
    return event, end, wrapper


def alternate_component(path):
    data = path.read_bytes()
    require(digest(data) == ALTERNATE_PROJECT, "Expected the saved BD Decay 255 lab project")
    _, _, native = project_event(data, NATIVE_CID, version=13)
    component = fields(native[53], 1)[3]
    require(digest(component) == ALTERNATE_COMPONENT, "Unexpected BD Decay 255 component state")
    return component


def projects(source, binary, *, alternate=None):
    records = {mode: (source / folder / "tr-editor.flp").read_bytes()
               for mode, (folder, _) in SOURCE.items()}
    for mode, data in records.items():
        require(digest(data) == SOURCE[mode][1], "Unexpected " + mode + " test project")
    _, _, native = project_event(records["stock"], NATIVE_CID)
    original = records["wrapped"]
    start, end, outer = project_event(original, CID)
    inner = fields(outer[53], 1)
    component = fields(native[53], 1)[3]
    require(unwrap(inner[3], native) == component and digest(component) == COMPONENT, "Different TR-808 state")
    if alternate is not None:
        require(len(alternate) == len(component), "Different component state size")
        for mode, cid in (("stock", NATIVE_CID), ("wrapped", CID)):
            _, _, wrapper = project_event(records[mode], cid)
            require(wrapper[53].count(component) == 1 and records[mode].count(component) == 1,
                    "Expected the component only in its state field")
            records[mode] = records[mode].replace(component, alternate, 1)
        original = records["wrapped"]
        start, end, outer = project_event(original, CID)
        _, _, native = project_event(records["stock"], NATIVE_CID)
        require(unwrap(fields(outer[53], 1)[3], native) == fields(native[53], 1)[3] == alternate,
                "Different alternate TR-808 state")
    outer[55] = str(binary).encode()
    body = pack(8, outer)
    updated = original[:start] + b"\xd5" + varint(len(body)) + body + original[end:]
    records["wrapped"] = updated[:18] + u32(len(updated) - 22) + updated[22:]
    return records


def observes_tr808(paths):
    return any(Path(path).name == "tr-808.vst3" for path in paths)


def trace_rows(folder, stem):
    lines = (folder / (stem + ".log")).read_text().splitlines()
    require(len(lines) == 2, f"Expected a single note pair in {stem}")
    rows = [dict(part.split("=", 1) for part in line.split()) for line in lines]
    for index, row in enumerate(rows):
        require(int(row["position"]) + int(row["offset"]) == index * 4725
                and int(row["offset"]) >= 0, f"Unexpected note timing in {stem}")
        velocity = (100, 64)[index]
        if stem == "midi":
            require(row["note"] == "36" and row["status"] == str((144, 128)[index])
                    and int(row["velocity"]) == velocity and row["present"] == row["playing"] == "true",
                    "Unexpected worker MIDI")
        else:
            require(row["pitch"] == "36" and row["type"] == str(index)
                    and row["bus"] == row["channel"] == "0"
                    and abs(float(row["velocity"]) - velocity / 127) < 1e-6,
                    "Unexpected VST3 event")
    return rows


def compare_pcm(stock, wrapped):
    shared = min(len(stock), len(wrapped))
    shared_differences = sum(stock[i:i + 2] != wrapped[i:i + 2] for i in range(0, shared, 2))
    suffix = stock[shared:] if len(stock) > len(wrapped) else wrapped[shared:]
    side = "stock" if len(stock) > len(wrapped) else "wrapped" if suffix else "none"
    nonzero = sum(bool(suffix[i] or suffix[i + 1]) for i in range(0, len(suffix), 2))
    return dict(shared_frames=str(shared // 2), shared_different_frames=str(shared_differences),
                longer=side, extra_frames=str(len(suffix) // 2), extra_nonzero_frames=str(nonzero),
                extra_peak=str(max(map(abs, suffix), default=0)))


def render(mode, folder, project, binary, worker, module_paths, *, event_trace, host_notes,
           host_lifecycle, replay_note_fields, preparation_frames, rate):
    folder.mkdir()
    log = folder / "engine.log"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("FL_WRAPPER_", "FL_FIXTURE_"))}
    env.update(LOCALAPPDATA=str(folder.parent / "localappdata"), FL_WRAPPER_TRACE=str(log))
    if event_trace and mode == "wrapped":
        env.update(FL_WRAPPER_TEST_MIDI_LOG=str(folder / "midi.log"),
                   FL_WRAPPER_TEST_VST3_MIDI_LOG=str(folder / "vst3-midi.log"))
    if (host_notes or host_lifecycle) and mode == "wrapped":
        env["FL_WRAPPER_LIFECYCLE_TRACE"] = str(folder / "host-notes.log")
    if replay_note_fields and mode == "wrapped":
        env["FL_WRAPPER_TEST_VST3_NOTE_FIELDS"] = "1,1"
    if preparation_frames is not None and mode == "wrapped":
        env["FL_WRAPPER_TEST_TR808_PREPARATION_FRAMES"] = str(preparation_frames)
        env["FL_WRAPPER_TEST_PREPARATION_LOG"] = str(folder / "preparation.log")
    observed, worker_modules = set(), set()
    with subprocess.Popen([FL, "/R", "/Ewav", "/O" + str(folder), str(project)],
                          env=env, creationflags=subprocess.CREATE_NO_WINDOW) as proc:
        deadline = time.monotonic() + 100
        try:
            while proc.poll() is None:
                observed.update(path.lower() for path in module_paths(proc.pid))
                if log.exists():
                    for pid in set(re.findall(r"load_ready pid=(\d+)", log.read_text(errors="replace"))):
                        worker_modules.update(path.lower() for path in module_paths(int(pid)))
                if time.monotonic() > deadline:
                    raise TimeoutError(mode)
                time.sleep(.07)
            require(proc.returncode == 0, f"{mode}: FL exited with {proc.returncode}")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)
    require(not running(), "Leftover FL/worker")
    require((str(binary).lower() in observed) == (mode == "wrapped"), "Wrong FL wrapper module")
    require(observes_tr808(observed) == (mode == "stock"), "Wrong TR-808 location")
    row = ET.Element("run", mode=mode, project_sha256=digest(project.read_bytes()))
    if mode == "wrapped":
        require(str(worker).lower() in worker_modules and observes_tr808(worker_modules), "Wrong worker modules")
        signal = re.findall(r"missed_blocks: (\d+), missed_frames: (\d+)", log.read_text())
        require(bool(signal) and set(signal) == {("0", "0")}, "Missing or nonzero bridge loss counters")
        row.attrib.update(missed_blocks="0", missed_frames="0")
        if preparation_frames is not None:
            preparation = (folder / "preparation.log").read_text().splitlines()
            require(set(preparation) == {f"tr808_preparation_frames={preparation_frames}"},
                    "TR-808 did not receive the selected preparation length")
            row.set("preparation_frames", str(preparation_frames))
        if event_trace:
            for stem in ("midi", "vst3-midi"):
                for event in trace_rows(folder, stem):
                    if stem == "vst3-midi" and replay_note_fields:
                        require(event.get("id") == event.get("flags") == "1",
                                "Note field replay did not reach TR-808")
                    ET.SubElement(row, stem, event)
        if host_notes or host_lifecycle:
            lines = (folder / "host-notes.log").read_text().splitlines()
        if host_lifecycle:
            calls = [match.groups() for line in lines
                     if (match := re.search(r" phase=(latency|tail)_samples_(\d+)$", line))]
            require(any(kind == "latency" for kind, _ in calls), "Missing host latency trace")
            for kind, value in calls:
                ET.SubElement(row, "host-query", metadata=kind, frames=value)
        if host_notes:
            notes = [line.split(" phase=process_note ", 1)[1]
                     for line in lines if " phase=process_note " in line]
            dropped = [line.rsplit("=", 1)[1]
                       for line in lines if " phase=process_note_dropped count=" in line]
            require(len(notes) == 2 and set(dropped) == {"0"}, "Incomplete host note trace")
            for index, note in enumerate(notes):
                event = dict(field.split("=", 1) for field in note.split())
                require(event["type"] == str(index) and event["pitch"] == "36", "Unexpected host note")
                ET.SubElement(row, "host-note", event)
    wav = folder / project.with_suffix(".wav").name
    track = samples(wav, rate=rate)
    row.attrib.update(audio_summary(str(wav)))
    row.attrib.update(measure(track, rate=rate))
    row.set("last_above_512", str(last_signal(track)))
    print(row.attrib, flush=True)
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--build", type=Path, default=ROOT / "target/tr808-trace-build/release")
    parser.add_argument("--source", type=Path, default=ROOT / "target/tr-editor-r03")
    parser.add_argument("--alternate-stock-project", type=Path,
                        help="Use the component state from the pinned BD Decay 255 lab FLP")
    parser.add_argument("--host-notes", action="store_true", help="Require a shell with latency-trace enabled")
    parser.add_argument("--host-lifecycle", action="store_true",
                        help="Record FL latency and tail queries with a latency-trace shell")
    parser.add_argument("--replay-note-fields", action="store_true",
                        help="Set the native note ID and flags to the values observed in the pinned FL project")
    parser.add_argument("--preparation-frames", type=int,
                        help="Set the diagnostic TR-808 worker's stopped preparation length")
    parser.add_argument("--no-event-trace", action="store_true",
                        help="Verify module paths, bridge counters and PCM on a distribution build")
    parser.add_argument("--expect-identical", action="store_true",
                        help="Fail after writing the report if the complete stock and bridge PCM differs")
    parser.add_argument("--rate", type=int, choices=(44100, 48000), default=44100,
                        help="Require this rate in the WAV header. Set FL's sample rate before running.")
    args = parser.parse_args()
    if args.no_event_trace and (args.host_notes or args.replay_note_fields or args.preparation_frames is not None):
        parser.error("--no-event-trace cannot be combined with diagnostic options")
    require(args.preparation_frames is None or 0 <= args.preparation_frames <= args.rate,
            "Preparation frames must be between zero and one second")
    out = args.output.resolve()
    require((ROOT / "target").resolve() in out.parents and not out.exists(), "Use a new folder under target")
    require(not running(), "Close FL and finish other worker tests")
    lab = load_script("tail_lab", "scripts/tail-fl-lab.py")
    control = load_script("tail_control", "scripts/tail-fl-control.py")
    wrapper = (args.build / "fl_wrapper.dll").resolve(strict=True)
    worker = (args.build / "fl-wrapper-worker.exe").resolve(strict=True)
    alternate = None if args.alternate_stock_project is None else alternate_component(args.alternate_stock_project)
    out.mkdir()
    profile = out / "userdata"
    shutil.copytree(lab.SOURCE, profile)
    _, binary = bundle(out, NAME, wrapper, worker)
    worker = binary.with_name(worker.name)
    redirect(profile / "FL Studio/Presets/Plugin database/Installed", "Generators", NAME, binary)
    report = ET.Element("tr808_midi", component_sha256=COMPONENT if alternate is None else ALTERNATE_COMPONENT,
                        wrapper_sha256=digest(binary.read_bytes()), worker_sha256=digest(worker.read_bytes()),
                        event_trace=str(not args.no_event_trace).lower())
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, lab.KEY, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
        initial, kind = winreg.QueryValueEx(key, "Shared data")
        temporary = str(profile) + "\\"
        require(not running(), "FL started independently")
        try:
            winreg.SetValueEx(key, "Shared data", 0, kind, temporary)
            for mode, data in projects(args.source, binary, alternate=alternate).items():
                project = out / (mode + ".flp")
                with project.open("xb") as file:
                    file.write(data)
                report.append(render(mode, out / mode, project, binary, worker, control.module_paths,
                                     event_trace=not args.no_event_trace,
                                     host_notes=args.host_notes or args.replay_note_fields,
                                     host_lifecycle=args.host_lifecycle,
                                     replay_note_fields=args.replay_note_fields,
                                     preparation_frames=args.preparation_frames, rate=args.rate))
                require(project.read_bytes() == data, "Test FLP changed")
        finally:
            require(winreg.QueryValueEx(key, "Shared data")[0] == temporary, "Shared data changed independently")
            winreg.SetValueEx(key, "Shared data", 0, kind, initial)
    comparison = compare_pcm(*(samples(out / mode / (mode + ".wav"), rate=args.rate)
                               for mode in SOURCE))
    ET.SubElement(report, "pcm-comparison", comparison)
    print(comparison, flush=True)
    ET.indent(report)
    ET.ElementTree(report).write(out / "result.xml", encoding="utf-8", xml_declaration=True)
    if args.expect_identical:
        require(comparison["longer"] == "none" and comparison["shared_different_frames"] == "0",
                f"Full PCM differs: {comparison}")


if __name__ == "__main__":
    main()
