"""Compare completion events with the original offline polling wait."""
import argparse
from datetime import datetime
import os
from pathlib import Path
import re
import statistics
import subprocess
import tempfile
import xml.etree.ElementTree as ET

from plugin_matrix import invoke

ROOT = Path(__file__).resolve().parents[1]
PROBE = ROOT / "target/release/fl-cost-profile.exe"
VSTS = Path("C:/Program Files/Common Files/VST3")
CASES = (
    ("fixture-effect", ROOT / "dist/FL Wrapper Test Effect.vst3", True),
    ("khs-gain", VSTS / "kiloHearts/kHs Gain.vst3", True),
    ("odin", VSTS / "Odin III.vst3", False),
)


def run(path, effect, strategy, seconds, wrapped=False, audio_hash=False):
    with tempfile.TemporaryDirectory(dir=ROOT / "target") as tmp:
        trace = Path(tmp) / "trace.txt"
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("FL_WRAPPER_")}
        env["FL_WRAPPER_TRACE"] = str(trace)
        if wrapped and strategy == "polling":
            env["FL_WRAPPER_OFFLINE_WAIT_POLLING"] = "1"
        cmd = [str(PROBE), str(path), "128", "--job-gate", "--offline",
               "--plugin-offline-mode", "--seconds", str(seconds)]
        if effect:
            cmd.append("--effect")
        if strategy == "polling":
            cmd.append("--wait-polling")
        if audio_hash:
            cmd.append("--audio-hash")
        if wrapped:
            name = "FL Rust Wrapper Effect.vst3" if effect else "FL Rust Wrapper.vst3"
            cmd.extend(["--wrapped", str(ROOT / "dist" / name)])
        code, output = invoke(cmd, env, max(90, seconds * 3))
        if code:
            raise RuntimeError(f"probe exit {code}: {output[-500:]}")
        values = dict(re.findall(r"\b([a-z0-9_]+)=([^\s]+)", output))
        if (values.get("offline_wait_failed") != "false" or
                values.get("offline_misses") != "0" or
                float(values.get("offline_peak", "0")) <= 0):
            raise RuntimeError(f"invalid audio run: {output[-500:]}")
        if wrapped:
            log = trace.read_text(encoding="utf-8") if trace.exists() else ""
            if "load_ready pid=" not in log or "offline_ready" not in log:
                raise RuntimeError("wrapper did not confirm inner offline processing")
            values["inner_fast"] = str("offline_ready" in log and "fast=true" in log).lower()
        keys = ("offline_wall_ms", "offline_cpu_ms", "offline_audio_s", "offline_misses",
                "offline_peak", "offline_wait_failed", "audio_hash", "inner_fast")
        return {k: values[k] for k in keys if k in values}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--seconds", type=int, default=10, choices=range(1, 61))
    parser.add_argument("--repeats", type=int, default=3, choices=range(1, 6))
    parser.add_argument("--nested-only", action="store_true", help="measure the complete two-worker bridge")
    args = parser.parse_args()
    if args.report.exists() or args.report.suffix.lower() != ".xml":
        parser.error("provide a new XML report path")
    root = ET.Element("offline_wait_study", date=datetime.now().astimezone().isoformat(),
                      scope="headless nested A/B" if args.nested_only else "headless direct A/B plus nested smoke, no FL baseline",
                      seconds=str(args.seconds), repeats=str(args.repeats))
    errors = 0
    for name, path, effect in (() if args.nested_only else CASES):
        group = ET.SubElement(root, "plugin", name=name, path=str(path))
        if not path.exists():
            ET.SubElement(group, "unavailable")
            continue
        for repeat in range(args.repeats):
            order = ("polling", "event") if repeat % 2 == 0 else ("event", "polling")
            for strategy in order:
                try:
                    result = run(path, effect, strategy, args.seconds)
                    ET.SubElement(group, "run", strategy=strategy, repeat=str(repeat), **result)
                    print(name, strategy, repeat, result["offline_wall_ms"], flush=True)
                except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
                    errors += 1
                    ET.SubElement(group, "error", strategy=strategy, detail=str(exc)[:600])
        for strategy in ("polling", "event"):
            rows = group.findall(f"run[@strategy='{strategy}']")
            if rows:
                ET.SubElement(group, "median", strategy=strategy,
                              wall_ms=f"{statistics.median(float(r.get('offline_wall_ms')) for r in rows):.3f}",
                              cpu_ms=f"{statistics.median(float(r.get('offline_cpu_ms')) for r in rows):.3f}")
    if args.nested_only:
        nested_cases = (
            ("khs-gain", CASES[1][1], True),
            ("fixture-instrument", ROOT / "dist/FL Wrapper Test.vst3", False),
        )
        for name, path, effect in nested_cases:
            group = ET.SubElement(root, "plugin", name=name, path=str(path))
            if not path.exists():
                ET.SubElement(group, "unavailable")
                continue
            for repeat in range(args.repeats):
                order = ("polling", "event") if repeat % 2 == 0 else ("event", "polling")
                for strategy in order:
                    try:
                        result = run(path, effect, strategy, args.seconds, wrapped=True,
                                     audio_hash=name.startswith("fixture"))
                        if result.get("inner_fast") != "true":
                            raise RuntimeError("inner offline fast path was not confirmed")
                        ET.SubElement(group, "run", strategy=strategy, repeat=str(repeat), **result)
                        print(name, strategy, repeat, result["offline_wall_ms"], flush=True)
                    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
                        errors += 1
                        ET.SubElement(group, "error", strategy=strategy, detail=str(exc)[:600])
            for strategy in ("polling", "event"):
                rows = group.findall(f"run[@strategy='{strategy}']")
                if rows:
                    ET.SubElement(group, "median", strategy=strategy,
                                  wall_ms=f"{statistics.median(float(r.get('offline_wall_ms')) for r in rows):.3f}",
                                  cpu_ms=f"{statistics.median(float(r.get('offline_cpu_ms')) for r in rows):.3f}")
            hashes = {r.get("audio_hash") for r in group.findall("run") if r.get("audio_hash")}
            if name.startswith("fixture"):
                group.set("audio_hash_match", str(len(hashes) == 1).lower())
                if len(hashes) != 1:
                    errors += 1
    for name, path, effect, wrapped in (() if args.nested_only else (
        ("fixture-direct", CASES[0][1], True, False),
        ("fixture-wrapped", ROOT / "dist/FL Wrapper Test.vst3", False, True),
    )):
        group = ET.SubElement(root, "audio_check", name=name)
        hashes = []
        for strategy in ("polling", "event"):
            try:
                result = run(path, effect, strategy, 2, wrapped=wrapped, audio_hash=True)
                ET.SubElement(group, "run", strategy=strategy, **result)
                hashes.append(result["audio_hash"])
            except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
                errors += 1
                ET.SubElement(group, "error", strategy=strategy, detail=str(exc)[:600])
        match = len(hashes) == 2 and hashes[0] == hashes[1]
        group.set("match", str(match).lower())
        if not match:
            errors += 1
    ET.indent(root)
    with args.report.open("xb") as output:
        ET.ElementTree(root).write(output, encoding="utf-8", xml_declaration=True)
    if errors:
        raise SystemExit(f"{errors} checks failed; see report")


if __name__ == "__main__":
    main()
