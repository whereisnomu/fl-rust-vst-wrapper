"""Check transport context through isolated worker and nested VST3 wrapper builds."""
import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
LAB = ROOT / "target/context-test"
DIRECT = ROOT / "target/release/fl-audio-regression.exe"
PROBE = LAB / "fl-probe.exe"
WORKER = LAB / "fl-wrapper-worker.exe"
WORKER32 = LAB / "fl-wrapper-worker-x86.exe"
WRAPPER = LAB / "wrapper/FL Rust Wrapper Effect.vst3"
WRAPPER_BIN = WRAPPER / "Contents/x86_64-win/FL Rust Wrapper Effect.vst3"


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def machine(path):
    with path.open("rb") as stream:
        header = stream.read(64)
        if header[:2] != b"MZ":
            raise ValueError(f"Not a PE binary: {path}")
        stream.seek(int.from_bytes(header[60:64], "little"))
        header = stream.read(6)
    if header[:4] != b"PE\0\0":
        raise ValueError(f"Invalid PE header: {path}")
    return int.from_bytes(header[4:6], "little")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path, help="New XML report path")
    args = parser.parse_args()
    if args.report.exists():
        parser.error("Report already exists")
    fixtures = {bits: LAB / f"test{bits}/Context Observer.vst3" for bits in (64, 32)}
    binaries = {bits: folder / f"Contents/{'x86_64' if bits == 64 else 'x86'}-win/Context Observer.vst3" for bits, folder in fixtures.items()}
    artifacts = [DIRECT, PROBE, WORKER, WORKER32, WRAPPER_BIN, *binaries.values(),
                 WRAPPER_BIN.parent / WORKER.name, WRAPPER_BIN.parent / WORKER32.name]
    before = {str(path.relative_to(ROOT)): sha(path) for path in artifacts}
    if any(machine(binaries[bits]) != value for bits, value in ((64, 0x8664), (32, 0x14c))):
        raise RuntimeError("Fixture architecture mismatch")
    if machine(WORKER) != 0x8664 or machine(WORKER32) != 0x14c:
        raise RuntimeError("Worker architecture mismatch")
    for worker in (WORKER, WORKER32):
        if sha(worker) != sha(WRAPPER_BIN.parent / worker.name):
            raise RuntimeError("Nested worker build mismatch")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("FL_WRAPPER_", "FL_FIXTURE_", "FL_PROBE_"))}
    env["FL_WRAPPER_WORKER"] = str(WORKER)
    root = ET.Element("context_regression", protocol="6", scope="isolated synthetic fixture; no FL Studio")
    for path, digest in before.items():
        ET.SubElement(root, "artifact", path=path, sha256=digest)
    for bits, fixture in fixtures.items():
        for mode, command, expected in (
            ("worker", [DIRECT, fixture, "--context"], "contexts=5 null=2 empty=1 partial=1 full=1 missed_frames=0"),
            ("nested", [PROBE, fixture, "--wrapped", WRAPPER, "--fixture", "--effect", "--context-chain"], "context_chain=pass cases=5 null=2 empty=1 partial=1 full=1"),
        ):
            run = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True,
                                 timeout=100, creationflags=subprocess.CREATE_NO_WINDOW)
            print(f"{bits}-bit {mode}: {run.stdout}", flush=True)
            if run.returncode != 0 or expected not in run.stdout:
                raise RuntimeError(f"{bits}-bit {mode} failed: {run.stderr} {run.stdout}")
            ET.SubElement(root, "run", architecture=str(bits), mode=mode, result="pass", expected=expected)
    if before != {str(path.relative_to(ROOT)): sha(path) for path in artifacts}:
        raise RuntimeError("An artifact changed during the test")
    ET.indent(root)
    with args.report.open("xb") as stream:
        ET.ElementTree(root).write(stream, encoding="utf-8", xml_declaration=True)


if __name__ == "__main__":
    main()
