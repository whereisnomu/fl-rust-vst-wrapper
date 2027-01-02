"""Check real finite stereo echoes through a private worker, without FL."""
import argparse
import os
from pathlib import Path
import subprocess
import xml.etree.ElementTree as ET

from audio_regression import ROOT, PROBE, digest


def run(effect, worker, output):
    paths = {"probe": PROBE.resolve(strict=True), "worker": worker.resolve(strict=True),
             "fixture": effect.resolve(strict=True)}
    hashes = {name: digest(path) for name, path in paths.items()}
    env = {k: v for k, v in os.environ.items() if not k.startswith(("FL_WRAPPER_", "FL_FIXTURE_"))}
    env["FL_WRAPPER_WORKER"] = str(paths["worker"])
    report = ET.Element("tail_regression", host="fl-audio-regression", rate="48000",
                        channels="2", fl_tested="false", automation_tested="false",
                        **{name + "_sha256": value for name, value in hashes.items()})
    for frames in (1, 511, 512, 513, 4410, 8192):
        case_env = dict(env, FL_FIXTURE_TAIL=str(frames), FL_FIXTURE_ECHO_FRAMES=str(frames))
        result = subprocess.run([paths["probe"], paths["fixture"], "--tail-audio"], cwd=ROOT,
                                env=case_env, text=True, capture_output=True, timeout=40,
                                creationflags=subprocess.CREATE_NO_WINDOW, check=True)
        expected = f"delay=4096 tail={frames} exact_samples=32768 missed_frames=0"
        if result.stdout.strip() != expected:
            raise ValueError(f"Unexpected tail result: {result.stdout!r}")
        ET.SubElement(report, "case", tail_frames=str(frames), delay_frames="4096",
                      exact_samples="32768", missed_frames="0")
        print(expected, flush=True)
    if any(digest(path) != hashes[name] for name, path in paths.items()):
        raise ValueError("Test binary changed during execution")
    ET.indent(report)
    with output.open("xb") as stream:
        ET.ElementTree(report).write(stream, encoding="utf-8", xml_declaration=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("effect", type=Path)
    parser.add_argument("worker", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    run(args.effect, args.worker, args.output)
