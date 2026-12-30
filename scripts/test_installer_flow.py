"""Exercise installer filesystem operations against a temporary FL profile."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from bundle_install import payload_manifest


@unittest.skipUnless(os.name == "nt", "Windows installer")
class InstallerFlowTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        spec = importlib.util.spec_from_file_location(
            "wrapper_installer", Path(__file__).resolve().parents[1] / "installer/installer.py"
        )
        self.installer = importlib.util.module_from_spec(spec)
        fake_exe = root / "setup.exe"
        fake_exe.write_bytes(b"test installer")
        with patch.object(sys, "executable", str(fake_exe)):
            spec.loader.exec_module(self.installer)
        app = self.installer
        self.db = root / "db"
        (self.db / "Installed").mkdir(parents=True)
        for kind in app.KINDS:
            (self.db / kind).mkdir()
        self.index = self.db / "Installed/.Plugins.ini"
        self.index.write_bytes(b"\xef\xbb\xbf[Existing]\r\n")
        self.modules = tuple(root / name for name in ("FL Rust Wrapper.vst3", "FL Rust Wrapper Effect.vst3"))
        payload = root / "payload"
        for module in self.modules:
            for name, machine in ((module.name, b"\x64\x86"), ("fl-wrapper-worker.exe", b"\x64\x86"),
                                  ("fl-wrapper-worker-x86.exe", b"\x4c\x01")):
                path = payload / module.name / "Contents/x86_64-win" / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"MZ" + bytes(58) + (64).to_bytes(4, "little") + b"PE\0\0" + machine)
        names = [module.name for module in self.modules]
        (payload / "payload-manifest.json").write_text(json.dumps(payload_manifest(payload, names)), encoding="utf-8")
        self.appdir = root / "app"
        startup = root / "startup"
        startup.mkdir()
        link = startup / "FL Rust Wrapper.lnk"
        self.original_index = self.index.read_bytes()
        self.originals = {}
        for module in self.modules:
            binary = module / "Contents/x86_64-win"
            binary.mkdir(parents=True)
            for name in (module.name, "fl-wrapper-worker.exe"):
                (binary / name).write_bytes(b"old")
            self.originals[module] = (binary / module.name).read_bytes()
        patches = [
            patch.dict(os.environ, {"LOCALAPPDATA": str(root)}),
            patch.multiple(app, APP=self.appdir, BACK=root / "back", DB=self.db, STARTUP=startup,
                           LINK=link, EXE=Path(sys.executable), PAYLOAD=payload, MODULES=self.modules),
            patch.multiple(app.menu, MODULE=self.modules[0], FX_MODULE=self.modules[1]),
            patch.object(app, "idle", return_value=True),
            patch.object(app, "shortcut", side_effect=lambda: link.write_bytes(b"shortcut")),
            patch.object(app, "migrate_legacy_shortcut"),
            patch.object(app.subprocess, "Popen"),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def test_install_updates_both_bundles_and_registration(self):
        self.installer.install()
        self.assertIn(b"FL Rust Wrapper", self.index.read_bytes())
        self.assertTrue((self.appdir / "installed.json").is_file())
        for module in self.modules:
            self.assertTrue((module / "Contents/x86_64-win/fl-wrapper-worker-x86.exe").is_file())

    def test_registration_failure_restores_bundles_and_index(self):
        register = self.installer.menu.register

        def fail_second(root):
            register(root)
            if root.name == "Effects":
                raise ValueError("simulated failure")

        with patch.object(self.installer.menu, "register", side_effect=fail_second):
            with self.assertRaisesRegex(ValueError, "simulated failure"):
                self.installer.install()
        self.assertEqual(self.index.read_bytes(), self.original_index)
        for module in self.modules:
            binary = module / "Contents/x86_64-win"
            self.assertEqual((binary / module.name).read_bytes(), self.originals[module])
            self.assertFalse((binary / "fl-wrapper-worker-x86.exe").exists())
