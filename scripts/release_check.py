"""Verify the installer, its embedded payload, and the current VST3 bundles."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

from bundle_install import payload_manifest

ROOT = Path(__file__).resolve().parents[1]
NAMES = ("FL Rust Wrapper.vst3", "FL Rust Wrapper Effect.vst3")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-manifest", type=Path)
    args = parser.parse_args()
    if args.write_manifest:
        manifest = payload_manifest(args.write_manifest, NAMES)
        with (args.write_manifest / "payload-manifest.json").open("x", encoding="utf-8") as out:
            json.dump(manifest, out, sort_keys=True, indent=2)
        return
    expected = payload_manifest(ROOT / "dist", NAMES)
    exe = ROOT / "releases/FL-Rust-Wrapper-Setup.exe"
    checksum = ROOT / "releases/FL-Rust-Wrapper-Setup.sha256"
    with exe.open("rb") as stream:
        actual_hash = hashlib.file_digest(stream, "sha256").hexdigest()
    if checksum.read_text(encoding="utf-8-sig").split()[0].lower() != actual_hash:
        raise SystemExit("Installer checksum mismatch")
    with tempfile.TemporaryDirectory() as directory:
        report = Path(directory) / "payload-report.json"
        subprocess.run(
            [str(exe), "--self-test", "--report", str(report)], check=True, timeout=120,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        if json.loads(report.read_text(encoding="utf-8")) != expected:
            raise SystemExit("Installer payload differs from dist")
    print("Release verified: checksum, embedded payload and dist match.")


if __name__ == "__main__":
    main()
