"""Verify the installer, its embedded payload, and the current VST3 bundles."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import xml.etree.ElementTree as ET

from bundle_install import payload_manifest

ROOT = Path(__file__).resolve().parents[1]
NAMES = ("FL Rust Wrapper.vst3", "FL Rust Wrapper Effect.vst3")
SCENARIOS = frozenset("""
direct-instrument direct-effect wrapped-instrument direct-delayed-instrument
wrapped-delayed-instrument wrapped-effect direct-midi-cc wrapped-midi-cc
direct-variable-blocks wrapped-variable-blocks direct-plugin-latency
wrapped-plugin-latency wrapped-reopen staged-parameter internal-analyzer
wrapped-crash wrapped-hang shutdown-hang headless-analysis packaged-editor
catalog-editor packaged-editor-latency packaged-editor-delayed-fixture
embedded-worker-editor compact-editor-capture
""".split())


def verify_beta(report, setup_hash):
    root = ET.parse(report).getroot()
    if (root.tag != "beta" or root.get("setup", "").lower() != setup_hash.lower()
            or root.get("editor") != "true" or len(root.findall("result")) != 1
            or root[-1].tag != "result" or root[-1].text != "passed"):
        raise ValueError("Expected a passed editor suite for this exact installer")
    rounds = {}
    for step in root[:-1]:
        index = int(step.get("round", "0"))
        name = step.get("case")
        names = rounds.setdefault(index, set())
        if step.tag != "passed" or name not in SCENARIOS or name in names:
            raise ValueError("Unknown or duplicate scenario")
        names.add(name)
    if (len(rounds) < 2 or set(rounds) != set(range(1, len(rounds) + 1))
            or any(names != SCENARIOS for names in rounds.values())):
        raise ValueError("Expected at least two full rounds with all editor and audio scenarios")


def verify_menu(db, backups, *, rehearse=False):
    """Read-only cross-check of current wrapper favourites and restoration plans."""
    import menu_bridge as menu
    active = set()
    for kind in ("Generators", "Effects"):
        folder = db / kind
        for path in folder.rglob("*.fst"):
            raw = path.read_bytes()
            try:
                fields = menu.parse(raw)[1]
            except ValueError:
                if menu.CID in raw or menu.FX_CID in raw:
                    raise ValueError(f"Unrecognized wrapper favourite: {path}")
                continue
            if fields.get(52) in (menu.CID, menu.FX_CID):
                active.add(path)
    plans = menu.recovery(db, backups, native=True)
    verified = {p for p, b, original, current, desired in plans
                if current != desired and desired == original == b.read_bytes()
                and menu.parse(original)[1].get(52) not in (menu.CID, menu.FX_CID)}
    if not active or active != verified:
        raise ValueError(f"Menu recovery mismatch: active={len(active)}, verified={len(verified)}, "
                         f"unmatched={sorted(active ^ verified)}")
    if rehearse:
        # No Installed index or modules in this tree. Use the same recovery
        # and atomic replacement path as the application, only on copies.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            test_db, originals = root / "favourites", root / "originals"
            missing = (root / "absent-instrument", root / "absent-effect")
            restored = {}
            for path, backup, original, current, _ in plans:
                target = test_db / path.relative_to(db)
                saved = originals / backup.relative_to(backups)
                if not target.resolve().is_relative_to(test_db) or not saved.resolve().is_relative_to(originals):
                    raise ValueError("Unexpected rehearsal path")
                for copy, data in ((target, current), (saved, original)):
                    copy.parent.mkdir(parents=True, exist_ok=True)
                    with copy.open("xb") as out:
                        out.write(data)
                restored[target] = original
            undo = menu.recovery(test_db, originals, modules=missing)
            if {row[0] for row in undo} != set(restored):
                raise ValueError("Incomplete rehearsal recovery")
            menu.apply(undo)
            if any(path.read_bytes() != expected for path, expected in restored.items()):
                raise ValueError("Rehearsal produced different preset bytes")
            if menu.recovery(test_db, originals, modules=missing):
                raise ValueError("Repeated recovery unexpectedly changes presets")
    return len(active)


def verify_session(app, startup, setup_hash, expected):
    """Audit the active runtime without executing it or modifying the profile."""
    if (app / "pending-install.json").exists():
        raise ValueError("Incomplete installation. Close FL Studio and rerun setup.")
    runtime = app / ("runtime-" + setup_hash[:16]) / "FL-Rust-Wrapper-Setup.exe"
    if ((app / "active-runtime.txt").read_text(encoding="utf-8") != str(runtime)
            or runtime.resolve() != runtime.absolute()
            or hashlib.sha256(runtime.read_bytes()).hexdigest() != setup_hash):
        raise ValueError("Active FL session runtime differs from this release")
    if json.loads((app / "installed.json").read_bytes()) != expected:
        raise ValueError("Installed inventory differs from this release")
    for name in ("FL Rust Wrapper.lnk", "FL Rust Menu.lnk"):
        if (startup / name).exists():
            raise ValueError(f"Check startup shortcut manually: {name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-manifest", type=Path)
    parser.add_argument("--beta-report", type=Path, help="Require two full editor rounds for the current setup")
    parser.add_argument("--installed", action="store_true", help="Also compare the current user's installed bundles")
    parser.add_argument("--session", action="store_true", help="Check active runtime, inventory, journal and legacy startup names")
    parser.add_argument("--menu", action="store_true", help="Check backups of active favourites without changing them")
    parser.add_argument("--rehearse-menu", action="store_true", help="Restore temporary copies with both modules absent")
    args = parser.parse_args()
    if args.rehearse_menu:
        args.menu = True
    if args.write_manifest:
        if args.beta_report or args.installed or args.menu or args.session:
            parser.error("Manifest creation and verification must be separate")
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
    if args.beta_report:
        verify_beta(args.beta_report, actual_hash)
        print("Full beta and editor rounds verified for the current installer hash.")
    if args.installed or args.session:
        installed = Path(os.environ["LOCALAPPDATA"]) / "Programs/Common/VST3"
        if payload_manifest(installed, NAMES) != expected:
            raise SystemExit("Installed bundles differ from dist")
        print("Installed instrument and effect match dist.")
    if args.session:
        verify_session(Path(os.environ["LOCALAPPDATA"]) / "FLRustWrapper",
                       Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs/Startup",
                       actual_hash, expected)
        print("Active session runtime and inventory match. No interrupted install or legacy shortcuts.")
    if args.menu:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Image-Line\Shared\Paths") as key:
            db = Path(winreg.QueryValueEx(key, "Shared data")[0]) / "FL Studio/Presets/Plugin database"
        count = verify_menu(db, Path(os.environ["LOCALAPPDATA"]) / "FLWrapperTest/menu-originals",
                            rehearse=args.rehearse_menu)
        print(f"Verified menu recovery plans for {count} active favourites. Live files unchanged.")
        if args.rehearse_menu:
            print(f"Restored {count} temporary copies byte-for-byte. Second pass had no changes.")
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
