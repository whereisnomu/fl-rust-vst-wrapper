"""Measure on-demand VST loading and paced audio callbacks without a DAW."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import os
from pathlib import Path
import re
import statistics
import struct
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET

from plugin_matrix import invoke

ROOT = Path(__file__).resolve().parents[1]
PROBE = ROOT / "target/release/fl-cost-profile.exe"
VSTS = Path("C:/Program Files/Common Files/VST3")
CASES = (
    ("Fixture effect", ROOT / "dist/FL Wrapper Test Effect.vst3", True),
    ("kHs Gain", VSTS / "kiloHearts/kHs Gain.vst3", True),
    ("Odin III", VSTS / "Odin III.vst3", False),
    ("Kontakt 8 empty", VSTS / "Kontakt 8.vst3", False),
)


def wrapper(effect):
    return ROOT / ("dist/FL Rust Wrapper Effect.vst3" if effect else "dist/FL Rust Wrapper.vst3")


def sample(path, effect, mode, block, scratch, *, state=None, offline=False, plugin_offline=False, lifecycle=False):
    with tempfile.TemporaryDirectory(prefix="run-", dir=scratch) as directory:
        trace = Path(directory) / "trace.txt"
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("FL_WRAPPER_")}
        env["FL_WRAPPER_TRACE"] = str(trace)
        cmd = [str(PROBE), str(path), str(block), "--job-gate"]
        if effect:
            cmd.append("--effect")
        if mode == "wrapped":
            cmd.extend(["--wrapped", str(wrapper(effect))])
        if state is not None:
            state_path = Path(directory) / "state.bin"
            state_path.write_bytes(state)
            cmd.extend(["--state", str(state_path)])
        if offline:
            cmd.append("--offline")
        if plugin_offline:
            cmd.append("--plugin-offline-mode")
        if lifecycle:
            cmd.append("--lifecycle")
        code, output = invoke(cmd, env, 100)
        if code:
            raise RuntimeError(f"probe exit {code}: {output[-600:]}")
        values = dict(re.findall(r"\b([a-z0-9_]+)=([^\s]+)", output))
        expected = "drop_return_ms" if lifecycle else "offline_wall_ms" if offline else "p99_us"
        if "ready_ms" not in values or expected not in values:
            raise RuntimeError(f"incomplete output: {output[-600:]}")
        return values


def preset_states():
    # Read only the previously generated, local test presets. No state is written to the report.
    from menu_bridge import parse, u32
    from recover_native import fields
    for path in sorted((ROOT / "target/preset-check").glob("preset-*.fst"))[:2]:
        _, outer = parse(path.read_bytes(), "Kontakt 8 (Rust)", version=10)
        preset = fields(outer[53], 1)[3]
        if preset[:5] != b"FLRW\x02" or len(preset) < 30:
            raise ValueError("unexpected test preset")
        path_size, state_size = struct.unpack_from("<II", preset, 5)
        if 30 + path_size + state_size != len(preset):
            raise ValueError("invalid test preset size")
        target = Path(preset[30:30 + path_size].decode())
        if target != CASES[3][1]:
            raise ValueError("test preset points to a different plugin")
        direct = preset[30 + path_size:]
        wrapped = b"SSV3\x01" + u32(len(preset)) + preset + bytes(4)
        yield path.stem, direct, wrapped


def special_study(args, scratch):
    root = ET.Element("vst_cost_profile", date=datetime.now().astimezone().isoformat(),
                      os_cache="uncontrolled", prewarm="disabled", rate="48000", block="128",
                      scope="headless, no DAW")
    if args.lifecycle_study:
        root.set("study", "two seconds idle followed by observed worker exit")
        for name, path, effect in CASES:
            if not path.exists():
                continue
            group = ET.SubElement(root, "plugin", name=name)
            for mode in ("direct", "wrapped"):
                try:
                    values = sample(path, effect, mode, 128, scratch, lifecycle=True)
                    ET.SubElement(group, "run", mode=mode, **values)
                except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
                    ET.SubElement(group, "error", mode=mode, detail=str(exc)[:600])
                write_report(root, args.report)
    elif args.preset_study:
        root.set("study", "on-demand preset loading, fresh worker")
        for name, direct, wrapped in preset_states():
            group = ET.SubElement(root, "preset", name=name, plugin="Kontakt 8")
            for repeat in range(args.repeats):
                for mode in ("direct", "wrapped") if repeat % 2 == 0 else ("wrapped", "direct"):
                    try:
                        values = sample(CASES[3][1], False, mode, 128, scratch,
                                        state=direct if mode == "direct" else wrapped)
                        ET.SubElement(group, "run", mode=mode, repeat=str(repeat), **values)
                    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
                        ET.SubElement(group, "error", mode=mode, detail=str(exc)[:600])
                    write_report(root, args.report)
        if not len(root):
            raise RuntimeError("no local test presets found")
    else:
        root.set("study", "independent unpaced direct endpoints, 30 seconds per instance")
        root.set("plugin_process_mode", "offline" if args.plugin_offline_mode else "realtime")
        root.set("midi", "32 simultaneous notes for instrument")
        for name, path, effect in CASES[:3]:
            group = ET.SubElement(root, "plugin", name=name)
            for jobs in (1, 2, 4):
                started = time.perf_counter()
                try:
                    with ThreadPoolExecutor(max_workers=jobs) as pool:
                        results = list(pool.map(lambda _: sample(path, effect, "direct", 128, scratch,
                                                                 offline=True, plugin_offline=args.plugin_offline_mode), range(4)))
                    wall = time.perf_counter() - started
                    run = ET.SubElement(group, "batch", jobs=str(jobs), instances="4",
                                        total_wall_s=f"{wall:.3f}",
                                        audio_s=f"{sum(float(v['offline_audio_s']) for v in results):.3f}",
                                        cpu_ms=f"{sum(float(v['offline_cpu_ms']) for v in results):.3f}")
                    for values in results:
                        ET.SubElement(run, "run", **values)
                except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
                    ET.SubElement(group, "error", jobs=str(jobs), detail=str(exc)[:600])
                write_report(root, args.report)
                print(name, "jobs", jobs, flush=True)
    write_report(root, args.report)


def write_report(root, path):
    temporary = path.with_suffix(".xml.tmp")
    if temporary.exists():
        raise FileExistsError(temporary)
    ET.indent(root)
    with temporary.open("xb") as file:
        ET.ElementTree(root).write(file, encoding="utf-8", xml_declaration=True)
    os.replace(temporary, path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--repeats", type=int, choices=range(1, 6), default=2)
    study = parser.add_mutually_exclusive_group()
    study.add_argument("--parallel-study", action="store_true")
    study.add_argument("--offline-study", action="store_true")
    study.add_argument("--preset-study", action="store_true")
    study.add_argument("--buffer-study", action="store_true")
    study.add_argument("--lifecycle-study", action="store_true")
    study.add_argument("--class-cache-study", action="store_true")
    parser.add_argument("--plugin-offline-mode", action="store_true")
    args = parser.parse_args()
    if args.plugin_offline_mode and not args.offline_study:
        parser.error("--plugin-offline-mode requires --offline-study")
    if args.report.exists() or args.report.suffix.lower() != ".xml":
        parser.error("provide a new XML report path")
    cases = [(name, path, effect) for name, path, effect in CASES if path.exists()]
    scratch = ROOT / "target" / "cost-profile"
    scratch.mkdir(exist_ok=True)
    if args.buffer_study:
        exe = ROOT / "target/release/fl-buffer-profile.exe"
        code, output = invoke([str(exe)], os.environ.copy(), 100)
        if code:
            raise RuntimeError(f"buffer probe exit {code}: {output[-600:]}")
        root = ET.Element("buffer_cost_profile", date=datetime.now().astimezone().isoformat(),
                          scope="stereo f32 copy microbenchmark, not plugin DSP")
        for line in output.splitlines():
            values = dict(re.findall(r"\b([a-z0-9_]+)=([^\s]+)", line))
            if values:
                ET.SubElement(root, "run", **values)
        if len(root) != 24:
            raise RuntimeError("incomplete buffer study")
        write_report(root, args.report)
        return
    if args.class_cache_study:
        exe = ROOT / "target/release/fl-class-cache-profile.exe"
        if not exe.exists():
            parser.error("build fl-class-cache-profile in release mode first")
        root = ET.Element("class_cache_profile", date=datetime.now().astimezone().isoformat(),
                          scope="in-process metadata cache, no audio instance", repeats="1000")
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("FL_WRAPPER_")}
        for name, path, _ in cases:
            try:
                code, output = invoke([str(exe), str(path)], env, 100)
                if code:
                    raise RuntimeError(f"probe exit {code}: {output[-600:]}")
                values = dict(re.findall(r"\b([a-z0-9_]+)=([^\s]+)", output))
                if values.get("hits") != "1000":
                    raise RuntimeError("incomplete cache probe")
                ET.SubElement(root, "plugin", name=name, **values)
            except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
                ET.SubElement(root, "error", plugin=name, detail=str(exc)[:600])
        write_report(root, args.report)
        return
    if not PROBE.exists():
        parser.error("build fl-cost-profile in release mode first")
    if not cases:
        parser.error("no local test plugins found")
    if args.offline_study or args.preset_study or args.lifecycle_study:
        special_study(args, scratch)
        return
    root = ET.Element("vst_cost_profile", date=datetime.now().astimezone().isoformat(),
                      rate="48000", quantum="128", pacing="realtime",
                      os_cache="uncontrolled", prewarm="disabled",
                      midi="periodic notes after endpoint warmup",
                      scope="headless, no DAW; direct already uses worker IPC")
    for name, path, effect in cases:
        group = ET.SubElement(root, "plugin", name=name)
        for block in (128, 512):
            for repeat in range(args.repeats):
                # Alternate order to reduce systematic first-run bias.
                for mode in (("direct", "wrapped") if repeat % 2 == 0 else ("wrapped", "direct")):
                    try:
                        values = sample(path, effect, mode, block, scratch)
                        ET.SubElement(group, "run", mode=mode, block=str(block),
                                      repeat=str(repeat), **values_without_block(values))
                        print(name, block, mode, repeat, "ready", values["ready_ms"],
                              "p99", values["p99_us"], flush=True)
                    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
                        ET.SubElement(group, "error", mode=mode, block=str(block),
                                      repeat=str(repeat), detail=str(exc)[:600])
                        print(name, block, mode, "ERROR", str(exc)[:160], flush=True)
                    write_report(root, args.report)
        for block in (128, 512):
            for mode in ("direct", "wrapped"):
                rows = [r for r in group.findall("run") if r.get("block") == str(block)
                        and r.get("mode") == mode]
                if rows:
                    fields = set.intersection(*(set(r.attrib) for r in rows))
                    fields -= {"mode", "block", "repeat"}
                    numeric = {}
                    for field in sorted(fields):
                        try:
                            numeric[field] = f"{statistics.median(float(r.get(field)) for r in rows):.3f}"
                        except ValueError:
                            pass
                    ET.SubElement(group, "median", mode=mode, block=str(block),
                                  runs=str(len(rows)), **numeric)
        write_report(root, args.report)
    if args.parallel_study:
        for name, path, effect in cases:
            if name not in ("Fixture effect", "Odin III"):
                continue
            group = ET.SubElement(root, "independent_processes", plugin=name, mode="wrapped")
            for jobs in ((1, 2, 4) if effect else (1, 2)):
                count = 4 if effect else 2
                started = time.perf_counter()
                try:
                    with ThreadPoolExecutor(max_workers=jobs) as pool:
                        results = list(pool.map(lambda _: sample(path, effect, "wrapped", 128, scratch),
                                                range(count)))
                    elapsed = time.perf_counter() - started
                    ET.SubElement(group, "run", jobs=str(jobs), instances=str(count),
                                  wall_s=f"{elapsed:.3f}", instances_per_s=f"{count / elapsed:.3f}")
                except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
                    ET.SubElement(group, "error", jobs=str(jobs), detail=str(exc)[:600])
                write_report(root, args.report)
    write_report(root, args.report)


def values_without_block(values):
    return {k: v for k, v in values.items() if k != "block"}


if __name__ == "__main__":
    main()
