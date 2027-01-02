import tempfile
import unittest
from pathlib import Path

from bundle_install import FileChanges, install_bundle, payload_manifest, verify_payload
import json
import io
import xml.etree.ElementTree as ET
from release_check import verify_beta, verify_session, SCENARIOS


class ReleaseReportTests(unittest.TestCase):
    def setUp(self):
        self.root = ET.Element("beta", setup="ABCD", editor="true")
        for index in ("1", "2"):
            for name in sorted(SCENARIOS):
                ET.SubElement(self.root, "passed", case=name, round=index)
        ET.SubElement(self.root, "result").text = "passed"

    def verify(self):
        verify_beta(io.BytesIO(ET.tostring(self.root)), "abcd")

    def test_complete_report_matches_hash(self):
        self.verify()
        self.root.set("setup", "stale")
        with self.assertRaises(ValueError):
            self.verify()

    def test_session_audit_detects_interruption_startup_and_runtime_drift(self):
        import hashlib
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            setup = hashlib.sha256(b"installer").hexdigest()
            exe = root / ("runtime-" + setup[:16]) / "FL-Rust-Wrapper-Setup.exe"
            exe.parent.mkdir()
            exe.write_bytes(b"installer")
            (root / "active-runtime.txt").write_text(str(exe), encoding="utf-8")
            (root / "installed.json").write_bytes(b"{}")
            verify_session(root, root, setup, {})
            for name in ("pending-install.json", "FL Rust Menu.lnk", "FL Rust Wrapper.lnk"):
                item = root / name
                item.touch()
                with self.assertRaises(ValueError):
                    verify_session(root, root, setup, {})
                self.assertTrue(item.exists())
                item.unlink()
            with self.assertRaisesRegex(ValueError, "inventory"):
                verify_session(root, root, setup, {"changed": {}})
            exe.write_bytes(b"wrong")
            with self.assertRaisesRegex(ValueError, "runtime"):
                verify_session(root, root, setup, {})

    def test_missing_case_rejected_even_with_passed_result(self):
        self.root.remove(self.root[0])
        with self.assertRaises(ValueError):
            self.verify()

    def test_duplicate_cannot_replace_missing_case(self):
        self.root[0].set("case", self.root[1].get("case"))
        with self.assertRaises(ValueError):
            self.verify()

    def test_partial_run_rejected(self):
        self.root.remove(self.root[-1])
        with self.assertRaises(ValueError):
            self.verify()


class BundleInstallTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "payload"
        self.dest = self.root / "installed"
        self.backup = self.root / "backup"
        self.source.mkdir()
        self.dest.mkdir()
        (self.source / "new.bin").write_bytes(b"new")
        (self.dest / "old.bin").write_bytes(b"old")

    def test_success_replaces_bundle_and_keeps_backup(self):
        with install_bundle(self.source, self.dest, self.backup):
            self.assertEqual((self.dest / "new.bin").read_bytes(), b"new")
            self.assertFalse((self.dest / "old.bin").exists())
        self.assertEqual((self.backup / "old.bin").read_bytes(), b"old")
        self.assertFalse((self.dest / "old.bin").exists())

    def test_later_failure_restores_original_bundle(self):
        with self.assertRaisesRegex(ValueError, "later failure"):
            with install_bundle(self.source, self.dest, self.backup):
                raise ValueError("later failure")
        self.assertEqual((self.dest / "old.bin").read_bytes(), b"old")
        self.assertFalse((self.dest / "new.bin").exists())
        self.assertEqual((self.backup / "old.bin").read_bytes(), b"old")

    def test_same_payload_keeps_directory_in_place(self):
        from unittest.mock import patch
        with patch("bundle_install.os.replace") as swap:
            with install_bundle(self.dest, self.dest, self.backup):
                swap.assert_not_called()
        self.assertEqual((self.backup / "old.bin").read_bytes(), b"old")

    def test_failed_fresh_install_leaves_no_bundle(self):
        dest = self.root / "fresh"
        with self.assertRaises(ValueError):
            with install_bundle(self.source, dest, self.backup):
                raise ValueError()
        self.assertFalse(dest.exists())

    def test_external_change_is_preserved(self):
        with self.assertRaisesRegex(RuntimeError, "changed"):
            with install_bundle(self.source, self.dest, self.backup):
                (self.dest / "new.bin").write_bytes(b"external")
                raise ValueError("later failure")
        self.assertEqual((self.dest / "new.bin").read_bytes(), b"external")
        self.assertEqual((self.backup / "old.bin").read_bytes(), b"old")

    def test_payload_tampering_is_rejected(self):
        manifest = payload_manifest(self.root, ["payload"])
        (self.root / "payload-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        self.assertEqual(verify_payload(self.root, ["payload"]), manifest)
        (self.source / "new.bin").write_bytes(b"corrupted")
        with self.assertRaisesRegex(ValueError, "manifest mismatch"):
            verify_payload(self.root, ["payload"])

    def test_partial_registration_is_rolled_back(self):
        index = self.root / "index.ini"
        entry = self.root / "entry.fst"
        index.write_bytes(b"original")
        files = FileChanges()

        def register():
            index.write_bytes(b"updated")
            entry.write_bytes(b"new")
            raise ValueError("registration failed")

        with self.assertRaises(ValueError):
            files.run((index, entry), register)
        files.rollback()
        self.assertEqual(index.read_bytes(), b"original")
        self.assertFalse(entry.exists())

    def test_rollback_preserves_external_edits(self):
        path = self.root / "index.ini"
        path.write_bytes(b"original")
        files = FileChanges()
        files.run((path,), lambda: path.write_bytes(b"updated"))
        path.write_bytes(b"external")
        with self.assertRaisesRegex(RuntimeError, "preserved"):
            files.rollback()
        self.assertEqual(path.read_bytes(), b"external")

    def test_missing_x86_worker_marks_bundle_unavailable(self):
        from menu_bridge import intact
        module = self.root / "Test.vst3"
        binary = module / "Contents/x86_64-win"
        binary.mkdir(parents=True)
        (binary / module.name).write_bytes(b"wrapper")
        (binary / "fl-wrapper-worker.exe").write_bytes(b"worker")
        self.assertFalse(intact(module))
        (binary / "fl-wrapper-worker-x86.exe").write_bytes(b"worker32")
        self.assertTrue(intact(module))
