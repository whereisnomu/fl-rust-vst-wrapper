"""Validate the project's XML records and their local links without network access."""
from pathlib import Path
from collections import Counter
import re
from urllib.parse import unquote, urlsplit
import xml.etree.ElementTree as ET

RECORDS = {
    "ROADMAP.xml": "roadmap",
    "GOAL.xml": "goal",
    "BUGS.xml": "bugs",
    "FL_VALIDATION.xml": "validation",
    "WORKLOG.xml": "worklog",
    "WRAPPER_ARCHITECTURE.xml": "architecture",
    "release-readiness.xml": "release-readiness",
}


def validate_sessions(evidence, filename, beta):
    from release_check import verify_beta
    sessions = ET.parse(evidence / filename).getroot()
    if (sessions.tag != "sessions" or len(sessions) != 2 or
            not re.fullmatch("[0-9a-f]{64}", sessions.get("setup_sha256", ""))):
        raise ValueError("Invalid FL session evidence")
    verify_beta(evidence / beta, sessions.get("setup_sha256"))
    for row, mode in zip(sessions, ("stock", "wrapped"), strict=True):
        state = str(mode == "wrapped")
        if (row.tag != "run" or row.get("mode") != mode or int(row.get("frames", "0")) <= 0
                or row.get("remaining") != "0"
                or any(row.get(k) != state for k in ("helper", "loaded", "sync_after_exit"))):
            raise ValueError("Unexpected FL session lifecycle")
    return sessions


def validate_audio(report):
    if (report.tag != "audio_regression" or report.get("rounds") != "10" or len(report) != 10
            or any(not re.fullmatch("[0-9a-f]{64}", report.get(key, ""))
                   for key in ("worker_sha256", "probe_sha256"))):
        raise ValueError("Invalid multi-instance audio evidence")
    for number, row in enumerate(report, 1):
        if (row.tag != "round" or row.get("number") != str(number) or len(row) != 3
                or int(row.get("shutdown_ms", "-1")) < 0):
            raise ValueError("Missing or incomplete audio round")
        for case, rate in zip(row, ("48000", "44100", "96000"), strict=True):
            if (case.tag != "render" or case.get("rate") != rate or case.get("live") != "8"
                    or case.get("exact_samples") != "196608" or int(case.get("ready_ms", "-1")) < 0):
                raise ValueError("Invalid multi-instance render")


def validate_queues(report, reference):
    # Same installed bundle and audio inventory, new probe and GUI fingerprint.
    if (report.tag != reference.tag or len(report) != len(reference)
            or not re.fullmatch("[0-9a-f]{64}", report.get("gui_fingerprint", ""))
            or report.get("gui_fingerprint") == reference.get("gui_fingerprint")
            or set(report.attrib) != set(reference.attrib)
            or any(report.get(k) != v for k, v in reference.attrib.items()
                   if k not in ("date", "gui_fingerprint"))):
        raise ValueError("Unexpected input queue test identity")
    for row, before in zip(report, reference, strict=True):
        fields = dict(row.attrib)
        if before.get("gui") == "pass":
            if not re.fullmatch(r"[1-9]\d*(,[1-9]\d*){3}", fields.pop("idle_responses", "")):
                raise ValueError("Missing hide/remove queue responses")
        if row.tag != "plugin" or len(row) or row.text or fields != before.attrib:
            raise ValueError("Plugin or result changed in input queue run")


def validate_recovery(fixture, failures):
    if (fixture.tag != "vendor_views" or failures.tag != fixture.tag
            or len(fixture) != 12 or len(failures) != 6):
        raise ValueError("Missing recovery trials")
    for root in (fixture, failures):
        if (not re.fullmatch("[0-9a-f]{64}", root.get("probe_sha256", ""))
                or any(case.tag != "case" or len(case) or case.text for case in root)):
            raise ValueError("Unexpected editor diagnostics")
    for cases, names in ((fixture[:2], ("fixture",)),
                         (failures, ("Dr Phase", "Flanger 117", "Electric Matter"))):
        for i, row in enumerate(cases):
            name = names[i // 2]
            if (row.get("name") != name or row.get("dpi") != ("default", "per-monitor")[i % 2]
                    or not re.fullmatch("[0-9a-f]{64}", row.get("worker_sha256", ""))):
                raise ValueError("Unexpected editor case or DPI")
            if name in ("fixture", "Electric Matter"):
                if (row.get("status") != "pass" or row.get("stage") != "editor"
                        or not re.fullmatch(r"[1-9]\d*,[1-9]\d*", row.get("idle_responses", ""))):
                    raise ValueError("Missing control result")
            elif (row.get("status"), row.get("stage"), row.get("worker_status")) != (
                    "worker-exit", "createView", "0xC0000005"):
                raise ValueError("Unexpected native editor result")
    for row in fixture[2:]:
        if (row.get("name") != "fixture-recovery" or row.get("status") != "pass"
                or row.get("workers") != "2" or row.get("native_attempts") != "1"
                or row.get("gains") != "0.25,0.75" or row.get("stereo_frames_per_gain") != "1024"
                or not re.fullmatch("[0-9a-f]{64}", row.get("wrapper_sha256", ""))):
            raise ValueError("Incomplete stereo recovery")


def validate_drums(evidence, previous, current):
    from drum_pair import PLUGINS, TONE, score, check_pair
    import hashlib
    ids = set()
    for filename, sessions in (("drum-before.xml", previous), ("drum-after.xml", current)):
        report = ET.parse(evidence / filename).getroot()
        if (report.tag != "drums" or report.get("setup_sha256") != sessions.get("setup_sha256")
                or report.get("template_sha256") != TONE
                or report.get("score_sha256") != hashlib.sha256(score()).hexdigest()
                or [p.get("name") for p in report] != list(PLUGINS)):
            raise ValueError("Unexpected FL drum project, setup or coverage")
        observed = set()
        for case in report:
            if (case.tag != "case" or len(case) != 2 or
                    not re.fullmatch("[0-9a-f]{32}", case.get("cid", ""))):
                raise ValueError("Incomplete drum pair")
            observed.add((case.get("name"), case.get("cid")))
            for row, mode in zip(case, ("stock", "wrapped"), strict=True):
                state = str(mode == "wrapped")
                if (row.tag != "run" or row.get("mode") != mode or row.get("remaining") != "0"
                        or any(row.get(k) != state for k in ("helper", "loaded", "sync_after_exit"))
                        or int(row.get("frames", "0")) < 75600 or row.get("rate") != "44100"
                        or row.get("channels") != "2" or row.get("width") != "2"
                        or not re.fullmatch("[0-9a-f]{64}", row.get("pcm_sha256", ""))):
                    raise ValueError("Wrong audio format or session state")
            if int(case[0].get("peak", "0")) <= 16:
                raise ValueError("Silent native reference")
            if filename == "drum-before.xml":
                if case.get("name") != "D-50" and (case[1].get("peak"), case[1].get("first_frame")) != ("0", "-1"):
                    raise ValueError("Unexpected original drum result")
            else:
                if any(not re.fullmatch(r"\d+(,\d+){7}", r.get("window_peaks", "")) for r in case):
                    raise ValueError("Missing signal windows")
                check_pair(case)
        if ids and observed != ids:
            raise ValueError("Different drum class IDs")
        ids = observed
    return {(name, cid) for name, cid in ids if name != "D-50"}


def validate_exports(mix, host, audio):
    import hashlib
    import math
    from check_fl_session import verify_faults
    from kontakt_pair import CID, ENTRIES, PIANO
    validate_audio(audio)
    expected_mix = hashlib.sha256(bytes(8192) + b"\x00\x20" * 12288).hexdigest()
    if (mix.tag != "export_regression" or len(mix) != 1
            or any(mix.get(k) != audio.get(k) for k in ("probe_sha256", "worker_sha256"))
            or any(mix.get(k) != "true" for k in ("recovered", "shutdown", "silence_ok"))
            or mix.get("trace") != "off" or mix.get("pcm_sha256") != expected_mix
            or mix.get("instances") != "2" or mix.get("repeated_failures") != "2"
            or (mix.get("frames"), mix.get("rate"), mix.get("channels"), mix.get("width"))
            != ("16384", "48000", "1", "2")):
        raise ValueError("Invalid masked export")

    def fault(row, kind, plugin):
        if len(row) != 1 or not re.fullmatch("[1-9][0-9]*", row[0].get("pid", "")):
            raise ValueError("Expected one failure per attempt")
        verify_faults(list(row), int(row[0].get("pid")), expected=kind)
        if (row[0].get("plugin"), row[0].get("frame"), row[0].get("attempt")) != (plugin, "0", "1"):
            raise ValueError("Incorrect plugin or failure position")

    fault(mix, "load_failed", "missing-lab.vst3")
    if (host.tag != "offline_vst3" or host.get("host") != "fl-ui-probe"
            or host.get("lab_sha256") != PIANO or host.get("cid") != CID or host.get("trace") != "off"
            or host.get("worker_sha256") != audio.get("worker_sha256")
            or (host.get("rate"), host.get("frames")) != ("44100", "49152")
            or any(not re.fullmatch("[0-9a-f]{64}", host.get(k, "")) for k in ("probe_sha256", "module_sha256"))):
        raise ValueError("Unexpected VST3 probe")
    expected = [(entry, state) for entry in ENTRIES for state in ("empty", "piano")]
    for row, case in zip(host, expected, strict=True):
        negative = case == ("portable", "piano")
        peak = float(row.get("peak", "-1"))
        if (row.tag != "run" or (row.get("entry"), row.get("state")) != case
                or not math.isfinite(peak) or peak < 0 or (peak == 0) != (negative or case[1] == "empty")
                or row.get("failed_blocks") != ("12" if negative else "0")):
            raise ValueError("Wrong audio or block status")
        if negative:
            fault(row, "timeout", "Kontakt 8.vst3")
            if row.get("footer") != "Export #1 timeout [" + row[0].get("instance")[-4:] + "]":
                raise ValueError("Wrong instance on screen")
        elif len(row) or row.get("footer") != "(Rust)":
            raise ValueError("Unexpected warning")


def validate_signal(report, audio):
    validate_audio(audio)
    if (report.tag != "signal_regression" or report.get("rate") != "48000"
            or report.get("stall_ms") != "160" or len(report) != 3
            or not re.fullmatch("[0-9a-f]{64}", report.get("fixture_sha256", ""))
            or any(report.get(k) != audio.get(k) for k in ("probe_sha256", "worker_sha256"))):
        raise ValueError("Invalid signal regression or mismatched build")
    for latency, row in zip((0, 173, 512), report, strict=True):
        delay = 4096 + latency
        expected = dict(latency=latency, delay=delay, exact=2 * (16384 - delay),
                        fixed_l=2, fixed_r=2, over_l=3, over_r=3, missed_frames=0,
                        live_callbacks=96, rust_allocations=0)
        affected = int(row.get("affected_callbacks", "-1"))
        silent = int(row.get("silent_frames", "-1"))
        if (row.tag != "run" or any(row.get(k) != str(v) for k, v in expected.items())
                or not 1 <= affected <= 16 or not affected <= silent <= affected * 256):
            raise ValueError("Signal regression failed")


def validate_regression(root):
    """Verify the checked-in runs independently of a new CI build."""
    evidence = root / "evidence"
    signal_audio = ET.parse(evidence / "signal-r02-audio.xml").getroot()
    validate_signal(ET.parse(evidence / "signal-r02.xml").getroot(), signal_audio)
    validate_exports(ET.parse(evidence / "export-r02.xml").getroot(),
                     ET.parse(evidence / "export-r02-host.xml").getroot(), signal_audio)
    validate_exports(*(ET.parse(evidence / f"export-r01{suffix}.xml").getroot()
                       for suffix in ("", "-host", "-audio")))
    validate_recovery(ET.parse(evidence / "vendor-fixture.xml").getroot(),
                      ET.parse(evidence / "audiority-views.xml").getroot())
    validate_audio(ET.parse(evidence / "recover-audio.xml").getroot())
    sessions = validate_sessions(evidence, "session-fl.xml", "beta-session.xml")
    repaired = validate_sessions(evidence, "repair-fl.xml", "beta-repair.xml")
    multi = validate_sessions(evidence, "multi-fl.xml", "beta-multi.xml")
    recovered = validate_sessions(evidence, "recover-fl.xml", "beta-recover.xml")
    if (len(ET.parse(evidence / "beta-recover.xml").findall("passed")) != 75
            or any(a.attrib != b.attrib for a, b in zip(multi, recovered, strict=True))):
        raise ValueError("Incomplete recovery release tests or changed FL output")
    if len(ET.parse(evidence / "beta-multi.xml").findall("passed")) != 75:
        raise ValueError("Expected three complete beta rounds")
    for row, prior in zip(multi, repaired, strict=True):
        if any(row.get(k) != prior.get(k) for k in ("rate", "width", "channels", "frames", "pcm_sha256")):
            raise ValueError("FL output changed in the multi-instance build")
    validate_audio(ET.parse(evidence / "audio-regression.xml").getroot())
    for row, prior in zip(repaired, sessions, strict=True):
        if (row.get("frames") != prior.get("frames") or row.get("rate") != "44100"
                or row.get("width") != "2" or row.get("channels") != "2"
                or not re.fullmatch("[0-9a-f]{64}", row.get("pcm_sha256", ""))):
            raise ValueError("Unexpected audio after installer update")
    render = ET.parse(evidence / "render-gui-final.xml").find("run[@mode='rust'][@index='1']")
    if render is None or repaired[1].get("pcm_sha256") != render.get("pcm_sha256"):
        raise ValueError("Wrapped PCM differs from reference render")
    before = validate_gui(root, sessions, "gui-regression.xml", "gui-report.html")
    current = validate_gui(root, multi, "multi-public.xml", "multi-public.html")
    latest = validate_gui(root, recovered, "recover-public.xml", "recover-public.html", queues=True)
    validate_queues(ET.parse(evidence / "input-queues.xml").getroot(),
                    ET.parse(evidence / "multi-public.xml").getroot())
    if current != before or current != latest:
        raise ValueError("Plugin coverage or outcome changed")
    drums = validate_sessions(evidence, "drums-fl.xml", "beta-drums.xml")
    from phase_pair import validate_phase
    validate_phase(ET.parse(evidence / "phase-sessions.xml").getroot(), drums.get("setup_sha256"))
    from kontakt_pair import validate_kontakt
    timeout = validate_sessions(evidence, "timeout-fl.xml", "beta-timeout.xml")
    validate_audio(ET.parse(evidence / "timeout-audio.xml").getroot())
    if any(a.attrib != b.attrib for a, b in zip(drums, timeout, strict=True)):
        raise ValueError("Reference export changed after timeout fix")
    old = ET.parse(evidence / "kontakt-before.xml").getroot()
    new = ET.parse(evidence / "kontakt-after.xml").getroot()
    validate_kontakt(old, drums.get("setup_sha256"), before=True)
    validate_kontakt(new, timeout.get("setup_sha256"))
    if any(a.get(k) != b.get(k) for a, b in zip(old[:6], new, strict=True)
           for k in ("project_sha256", "pcm_sha256")):
        raise ValueError("Different Kontakt projects or audio after timeout fix")
    if (len(ET.parse(evidence / "beta-drums.xml").findall("passed")) != 75
            or any(a.attrib != b.attrib for a, b in zip(recovered, drums, strict=True))):
        raise ValueError("Incomplete drum release tests or changed FL output")
    validate_audio(ET.parse(evidence / "drums-audio.xml").getroot())
    expected = latest.copy()
    for name, cid in validate_drums(evidence, recovered, drums):
        was = (name, "VST3", "instrument", cid, "Installed", "pass", "silent", "64")
        if expected.pop(was, 0) != 1:
            raise ValueError(f"Missing original silent row for {name}")
        expected[(name, "VST3", "instrument", cid, "favourite", "pass", "signal", "64")] += 1
    if validate_gui(root, drums, "drums-public.xml", "drums-public.html",
                    queues=True, signals=144) != expected:
        raise ValueError("Expected five newly routed drums with signal and unchanged coverage elsewhere")
    if validate_gui(root, timeout, "timeout-public.xml", "timeout-public.html",
                    queues=True, signals=144) != expected:
        raise ValueError("Coverage or audio/GUI result changed after FL-017")
    from roland_pair import validate as validate_roland, validate_trials
    from release_check import verify_beta
    roland = ET.parse(evidence / "roland-after.xml").getroot()
    setup = roland.get("setup_sha256")
    projects = validate_roland(ET.parse(evidence / "roland-before.xml").getroot(),
                               timeout.get("setup_sha256"), before=True)
    validate_trials(ET.parse(evidence / "roland-trials.xml").getroot(), projects)
    if setup == timeout.get("setup_sha256") or validate_roland(roland, setup) != projects:
        raise ValueError("Expected a new installer and unchanged D-50 projects")
    verify_beta(evidence / "beta-roland.xml", setup)
    if len(ET.parse(evidence / "beta-roland.xml").findall("passed")) != 75:
        raise ValueError("Incomplete D-50 build checks")
    validate_audio(ET.parse(evidence / "roland-audio.xml").getroot())
    if validate_gui(root, roland, "roland-public.xml", "roland-public.html",
                    queues=True, signals=144) != expected:
        raise ValueError("Coverage or audio/GUI result changed after FL-016")
    validate_soak(evidence / "editor-soak.xml", sessions)
    validate_soak(evidence / "multi-soak.xml", multi, expected_growth={"Purity_x64"})
    validate_soak(evidence / "multi-soak-repeat.xml", multi)
    validate_soak(evidence / "input-stress.xml", multi, queues=True)
    validate_history(evidence / "purity-history.xml", multi)
    history = ET.parse(evidence / "input-history.xml").getroot()
    soak = ET.parse(evidence / "input-stress.xml").getroot()
    if (history.tag != "history" or history.get("cycles") != "16" or len(history) != 6
            or history.get("plugin") != "Purity_x64"
            or any(history.get(key) != soak.get(key) for key in ("setup_sha256", "probe_sha256"))):
        raise ValueError("Invalid input history")
    for i, run in enumerate(history, 1):
        if (run.tag != "run" or run.get("number") != str(i) or len(run) != 33
                or run[-1].tag != "case" or run[-1].get("idle_checks") != "32"
                or int(run[-1].get("idle_responses", "0")) < 32 or len(run[-1]) != 2):
            raise ValueError("Incomplete Purity run")
        verify_samples(run)
    jump = history[2]
    if (jump[-1][0].get("ui_changes") != "0:2:msctf,imm32|6:3:textinputframework,coremessaging,msctf,imm32"
            or any([int(jump[12+i].get(k)) - int(jump[10+i].get(k))
                    for k in ("gdi", "user", "handles")] != delta
                   for i, delta in enumerate(([3, 9, 47], [0, 0, 0])))):
        raise ValueError("Unexpected change at the UI transition")


def validate_history(path, sessions):
    history = ET.parse(path).getroot()
    if (history.tag != "history" or history.get("cycles") != "128" or len(history) != 257
            or history.get("setup_sha256") != sessions.get("setup_sha256")
            or history[-1].tag != "case" or history[-1].get("status") != "pass"
            or history.get("plugin") != "Purity_x64" or len(history[-1]) != 2):
        raise ValueError("Invalid Purity history")
    verify_samples(history)


def verify_samples(history):
    from editor_soak import LIMITS
    from statistics import median
    growth = False
    for i, role in enumerate(("host", "worker")):
        rows = history[i:-1:2]
        counters = history[-1][i]
        if (counters.get("role") != role or any(row.tag != "sample" or row.get("role") != role
                or row.get("index") != str(j) for j, row in enumerate(rows))):
            raise ValueError("Missing Purity sample")
        for key, limit in LIMITS.items():
            values = [int(row.get(key, "-1")) for row in rows]
            start, end = median(values[4:7]), median(values[-3:])
            counter = counters.find(key)
            expected = dict(start=str(start), end=str(end), peak=str(max(values)))
            if end - start > limit:
                growth = True
                expected["samples"] = ",".join(map(str, values))
            if min(values) < 0 or counter is None or counter.attrib != expected:
                raise ValueError("Purity history disagrees with counters")
    if history[-1].get("status") != ("growth" if growth else "pass"):
        raise ValueError("Purity status disagrees with samples")


def validate_soak(path, sessions, expected_growth=frozenset(), *, queues=False):
    from editor_soak import LIMITS
    soak = ET.parse(path).getroot()
    if (soak.tag != "editor_soak" or soak.get("cycles") != "32"
            or soak.get("setup_sha256") != sessions.get("setup_sha256")
            or not re.fullmatch("[0-9a-f]{64}", soak.get("probe_sha256", ""))):
        raise ValueError("Invalid editor soak identity")
    cases = {"fixture": "fixture", "Dr Phase": "parameters",
             **dict.fromkeys(("D-50", "Serum 2", "kHs Gain", "Purity_x64"), "native")}
    for case in soak:
        mode = cases.pop(case.get("name"), None)
        roles = ["host", "worker"] if mode == "native" else ["host"]
        status = "growth" if case.get("name") in expected_growth else "pass"
        if (not mode or case.tag != "case" or case.get("mode") != mode
                or case.get("status") != status or [p.get("role") for p in case] != roles):
            raise ValueError("Unexpected editor soak case or worker")
        if queues:
            if not re.fullmatch(r"0:\d+:[a-z0-9,]*(?:\|\d+:\d+:[a-z0-9,]*)*",
                                case[0].get("ui_changes", "")):
                raise ValueError("Missing host UI observations")
            if mode == "native" and (case.get("idle_checks") != "64"
                                     or int(case.get("idle_responses", "0")) < 64):
                raise ValueError("Missing native input queue observations")
        growth = set()
        for process in case:
            if process.tag != "process" or [node.tag for node in process] != list(LIMITS):
                raise ValueError("Incomplete process counters")
            for node in process:
                start, end, peak = (int(node.get(k, "-1")) for k in ("start", "end", "peak"))
                if min(start, end) < 0 or max(start, end) > peak:
                    raise ValueError("Invalid editor resource counters")
                if end-start > LIMITS[node.tag]:
                    growth.add((process.get("role"), node.tag, end-start))
        expected = {("host", "gdi", 3), ("host", "user", 9), ("host", "handles", 47)}
        if growth != (expected if status == "growth" else set()):
            raise ValueError("Unexpected resource growth")
    if cases:
        raise ValueError("Missing editor soak cases")


def validate_gui(root, sessions, filename, html, queues=False, signals=139):
    evidence = root / "evidence"
    report = ET.parse(evidence / filename).getroot()
    if (report.tag != "regression" or sessions.get("setup_sha256") != report.get("setup_sha256")
            or any(not re.fullmatch("[0-9a-f]{64}", report.get(key, ""))
                   for key in ("audio_fingerprint", "gui_fingerprint"))):
        raise ValueError("Missing or invalid build fingerprints")
    ids = {line.split()[0] for line in
           (root / "scripts/controller_regression.txt").read_text(encoding="utf-8").splitlines()}
    if len(ids) != 34 or not ids.issubset({p.get("cid") for p in report if p.get("gui") == "pass"}):
        raise ValueError("Incomplete controller regression coverage")
    if (Counter(p.get("gui") for p in report) != {"pass": 147, "parameter_ui": 2}
            or Counter(p.get("audio") for p in report) != {"signal": signals, "silent": 149-signals}):
        raise ValueError("Regression totals differ from the documented run")
    for row in report:
        extra = set()
        if queues and row.get("gui") == "pass":
            if not re.fullmatch(r"[1-9]\d*(,[1-9]\d*){3}", row.get("idle_responses", "")):
                raise ValueError("Missing or incomplete editor queue responses")
            extra.add("idle_responses")
        if (row.tag != "plugin" or len(row) or row.text or row.get("worker_bits") not in {"32", "64"}
                or set(row.attrib) - extra - {"name", "format", "kind", "cid", "source", "gui", "audio",
                                     "worker_bits", "ready_ms", "peak", "first_signal_frame"}
                or (row.get("audio") == "signal") != row.get("first_signal_frame", "").isdigit()):
            raise ValueError("Unexpected regression data")
    page = (evidence / html).read_text(encoding="utf-8")
    if (page.count('<tr data-group=') != len(report)
            or any(re.search(r"[a-zA-Z]:[\\/]", text) for text in
                   (page, ET.tostring(report, encoding="unicode")))):
        raise ValueError("Dashboard row count mismatch or local drive path in evidence")
    from gui_batch import dashboard
    windows = ET.Element("gui_checks")
    entries = []
    for i, row in enumerate(report):
        source = row.get("source")
        if source not in ("Installed", "favourite"):
            raise ValueError("Unknown plugin source")
        key = dict(name=row.get("name"), entry=f"{source}/{i}", cid=row.get("cid"), format=row.get("format"))
        audio = ET.Element("plugin", **key, outcome=row.get("audio"))
        ET.SubElement(audio, "rust", status=row.get("audio"), inner_ready_ms=row.get("ready_ms"))
        entries.append(audio)
        ET.SubElement(windows, "plugin", **key, status=row.get("gui"))
    if page != dashboard(entries, windows):
        raise ValueError("Dashboard does not match the regression XML")
    fields = ("name", "format", "kind", "cid", "source", "gui", "audio", "worker_bits")
    return Counter(tuple(row.get(k) for k in fields) for row in report)


def validate_roadmap(plan, goal):
    states = {}
    phases = set()
    for phase in plan.findall("phase"):
        label = phase.get("id")
        if not label or label in phases or not phase.findall("task"):
            raise ValueError("Missing or repeated phase, or no tasks")
        phases.add(label)
        for task in phase.findall("task"):
            key = task.get("id", "")
            status = task.get("status")
            if not re.fullmatch(r"R[0-9]{2,}", key) or key in states:
                raise ValueError(f"Invalid or duplicate task {key}")
            if (status not in {"planned", "active", "blocked", "done"}
                    or any(not (task.findtext(k) or "").strip()
                           for k in ("title", "scope", "action", "accept"))):
                raise ValueError(f"Incomplete task {key}")
            # Tasks in the file must be in topological order.
            deps = task.get("depends", "").split()
            if len(set(deps)) != len(deps) or any(dep not in states for dep in deps):
                raise ValueError(f"Invalid prerequisite for {key}")
            if status in {"active", "done"} or key == plan.get("next"):
                if any(states[dep] != "done" for dep in deps):
                    raise ValueError(f"Unfinished prerequisite for {key}")
            if status == "done":
                link = task.find("evidence/link")
                target = urlsplit(link.get("href", "") if link is not None else "")
                if (not target.path or target.scheme or target.netloc
                        or not (task.findtext("evidence/link") or "").strip()):
                    raise ValueError(f"Missing local evidence for {key}")
            states[key] = status
    if not states:
        raise ValueError("Empty plan")
    if plan.get("status") == "done":
        if plan.get("next") or any(status != "done" for status in states.values()):
            raise ValueError("Unfinished plan")
        return
    action = goal.find("./milestone[@status='active']/next_action")
    if (plan.get("status") != "active" or states.get(plan.get("next")) not in {"planned", "active"}
            or action is None or action.get("ref") != plan.get("next")):
        raise ValueError("Next task must be ready and agree with GOAL.xml")


def validate(root: Path) -> list[str]:
    errors = []
    documents = {}
    for filename, tag in RECORDS.items():
        path = root / filename
        try:
            document = ET.parse(path).getroot()
        except (OSError, ET.ParseError) as error:
            errors.append(f"{filename}: {error}")
            continue
        documents[filename] = document
        if document.tag != tag or document.get("version") != "1":
            errors.append(f"{filename}: expected {tag} version 1")
        if not (document.findtext("title") or "").strip():
            errors.append(f"{filename}: missing title")
        for node in document.iter("section"):
            if not (node.findtext("title") or "").strip():
                errors.append(f"{filename}: section without title")
        for node in document.iter("list"):
            if node.get("ordered") not in {"true", "false"} or any(
                child.tag != "item" for child in node
            ):
                errors.append(f"{filename}: invalid list")
        for table in document.iter("table"):
            rows = list(table)
            width = len(rows[0]) if rows else 0
            if (not width or rows[0].tag != "header" or any(
                row.tag != "row" for row in rows[1:]
            ) or any(len(row) != width or any(c.tag != "cell" for c in row) for row in rows)):
                errors.append(f"{filename}: invalid table")
        for link in document.iter("link"):
            href = link.get("href", "")
            target = urlsplit(href)
            if not href:
                errors.append(f"{filename}: empty link")
            elif not target.scheme and target.path:
                if not (path.parent / unquote(target.path)).exists():
                    errors.append(f"{filename}: missing link target {href}")
    if "ROADMAP.xml" in documents and "GOAL.xml" in documents:
        try:
            validate_roadmap(documents["ROADMAP.xml"], documents["GOAL.xml"])
        except ValueError as error:
            errors.append(f"ROADMAP.xml: {error}")
    try:
        validate_regression(root)
    except (OSError, ValueError, ET.ParseError, IndexError) as error:
        errors.append(f"GUI regression: {error}")
    return errors


if __name__ == "__main__":
    problems = validate(Path(__file__).resolve().parents[1])
    if problems:
        print("\n".join(problems))
        raise SystemExit(1)
    print("XML records and local links OK")
