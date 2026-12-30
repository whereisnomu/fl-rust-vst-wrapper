"""Measure complete cached CLI invocations using a verified lab WAV."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET

from wav_cache import file_hash


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("manifest", "fl", "source", "report"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--trust-file-metadata", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.runs <= 100:
        parser.error("--runs must be between 1 and 100")
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    script = Path(__file__).with_name("wav_cache.py")
    report = ET.Element("cache-benchmark", scope="cached CLI including dependency checks",
                        dependencies="as declared by caller", runs=str(args.runs),
                        metadata_index=str(args.trust_file_metadata))
    with tempfile.TemporaryDirectory(prefix="wav-benchmark-") as tmp:
        root = Path(tmp)
        common = ["--manifest", str(args.manifest.resolve()), "--fl", str(args.fl.resolve()),
                  "--cache", str(root / "cache")]
        if args.trust_file_metadata:
            common.append("--trust-file-metadata")
        subprocess.run([sys.executable, str(script), "seed", *common, "--source", str(args.source.resolve())],
                       check=True, capture_output=True, creationflags=flags)
        expected = file_hash(args.source)
        times = []
        for i in range(args.runs):
            output = root / f"output-{i}.wav"
            start = time.perf_counter()
            result = subprocess.run([sys.executable, str(script), "render", *common, "--output", str(output)],
                                    check=True, capture_output=True, text=True, creationflags=flags)
            elapsed = time.perf_counter() - start
            if json.loads(result.stdout)["result"] != "hit" or file_hash(output) != expected:
                raise RuntimeError("Cache verification failed")
            times.append(elapsed)
            ET.SubElement(report, "run", index=str(i), seconds=f"{elapsed:.6f}", sha256=expected)
        report.set("median_s", f"{statistics.median(times):.6f}")
    ET.indent(report)
    ET.ElementTree(report).write(args.report, encoding="utf-8", xml_declaration=True)
    print(ET.tostring(report, encoding="unicode"))


if __name__ == "__main__":
    main()
