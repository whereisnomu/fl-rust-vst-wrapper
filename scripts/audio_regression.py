"""Verify concurrent renders against the fixture, independent of the FL profile."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import subprocess
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
PROBE = ROOT / "target/release/fl-audio-regression.exe"
EFFECT = ROOT / "dist/FL Wrapper Test Effect.vst3"
WORKER = ROOT / "dist/FL Rust Wrapper Effect.vst3/Contents/x86_64-win/fl-wrapper-worker.exe"


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify_signal(effect, env):
    report = ET.Element("signal_regression", probe_sha256=digest(PROBE),
                        worker_sha256=digest(WORKER), fixture_sha256=digest(effect),
                        rate="48000", stall_ms="160")
    for latency in (0, 173, 512):
        run = subprocess.run([PROBE, effect, "--signal"], cwd=ROOT, timeout=40,
                             env=dict(env, FL_FIXTURE_FAULT="signal", FL_FIXTURE_LATENCY=str(latency)),
                             check=True, stdout=subprocess.PIPE, text=True,
                             creationflags=subprocess.CREATE_NO_WINDOW)
        print(run.stdout, end="", flush=True)
        values = dict(item.split("=", 1) for item in run.stdout.split())
        ET.SubElement(report, "run", latency=str(latency), **values)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--signal-fixture", type=Path, help="Test signal faults, dry delay and forced worker stall")
    parser.add_argument("--report", type=Path, default=ROOT / "target/audio-regression.xml")
    args = parser.parse_args()
    if not 1 <= args.rounds <= 100 or args.report.exists():
        parser.error("Use 1..100 rounds and a new report path")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("FL_WRAPPER_", "FL_FIXTURE_"))}
    env["FL_WRAPPER_WORKER"] = str(WORKER)
    if args.signal_fixture:
        report = verify_signal(args.signal_fixture.resolve(strict=True), env)
        ET.indent(report)
        with args.report.open("xb") as out:
            ET.ElementTree(report).write(out, encoding="utf-8")
        return
    report = ET.Element("audio_regression", probe_sha256=digest(PROBE),
                        worker_sha256=digest(WORKER), rounds=str(args.rounds))
    for i in range(args.rounds):
        run = subprocess.run([PROBE, EFFECT], cwd=ROOT, env=env, text=True, timeout=90,
                             stdout=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW)
        print(run.stdout, end="", flush=True)
        run.check_returncode()
        lines = run.stdout.splitlines()
        row = ET.SubElement(report, "round", number=str(i + 1))
        if len(lines) != 7 or not re.fullmatch(r"stopped=8 shutdown_ms=\d+", lines[-1]):
            raise RuntimeError("Missing complete shutdown")
        row.set("shutdown_ms", lines[-1].split("=")[-1])
        for n, rate in enumerate(("48000", "44100", "96000")):
            result = re.fullmatch(rf"rate={rate} live=8 ready_ms=(\d+)", lines[n*2])
            if not result or lines[n*2+1] != "exact_samples=196608":
                raise RuntimeError(f"Unverified pass at {rate}")
            ET.SubElement(row, "render", rate=rate, live="8", exact_samples="196608",
                          ready_ms=result[1])
    ET.indent(report)
    with args.report.open("xb") as out:
        ET.ElementTree(report).write(out, encoding="utf-8")


if __name__ == "__main__":
    main()
