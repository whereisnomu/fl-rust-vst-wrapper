"""Run the stereo boundary-impulse fixture without using FL or changing its profile."""
import argparse
import os
from pathlib import Path
import subprocess
import xml.etree.ElementTree as ET

from audio_regression import ROOT, PROBE, WORKER, digest


def run(effect, output):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("FL_WRAPPER_", "FL_FIXTURE_"))}
    env.update(FL_WRAPPER_WORKER=str(WORKER), FL_FIXTURE_LATENCY="512")
    before = {name: digest(path) for name, path in (("probe", PROBE), ("worker", WORKER), ("fixture", effect))}
    result = subprocess.run([PROBE, effect, "--impulse"], cwd=ROOT, env=env, text=True,
                            capture_output=True, timeout=40, creationflags=subprocess.CREATE_NO_WINDOW,
                            check=True)
    if result.stdout.strip() != "delay=4608 impulses=6 exact_samples=32768 missed_frames=0":
        raise ValueError("Unexpected impulse test output: " + result.stdout)
    if any(digest(path) != before[name] for name, path in (("probe", PROBE), ("worker", WORKER), ("fixture", effect))):
        raise ValueError("Test binary changed during execution")
    root = ET.Element("impulse", host="fl-audio-regression", rate="48000", channels="2",
                      fixture_latency="512", pipeline_latency="4096", total_latency="4608",
                      positions="0,511,512,513,8191,8192", exact_samples="32768", missed_frames="0",
                      **{name + "_sha256": value for name, value in before.items()})
    with output.open("xb") as stream:
        ET.ElementTree(root).write(stream, encoding="utf-8", xml_declaration=True)
    print(result.stdout.strip())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("effect", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    run(args.effect.resolve(strict=True), args.output.resolve())
