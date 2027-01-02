"""Exercise installer filesystem operations against a temporary FL profile."""
import importlib.util
import json
import os
import subprocess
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
        root = Path(temp.name) / "Профиль тест FL"
        root.mkdir()
        spec = importlib.util.spec_from_file_location(
            "wrapper_installer", Path(__file__).resolve().parents[1] / "installer/installer.py"
        )
        self.installer = importlib.util.module_from_spec(spec)
        self.python = sys.executable
        fake_exe = root / "setup.exe"
        fake_exe.write_bytes(b"test installer")
        with patch.object(sys, "executable", str(fake_exe)):
            spec.loader.exec_module(self.installer)
        app = self.installer
        self.real_popen = app.subprocess.Popen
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
            patch.object(sys, "executable", str(fake_exe)),
            patch.dict(os.environ, {"LOCALAPPDATA": str(root)}),
            patch.multiple(app, APP=self.appdir, BACK=root / "back", DB=self.db, STARTUP=startup,
                           LINK=link, EXE=self.appdir / "setup.exe", PAYLOAD=payload, MODULES=self.modules),
            patch.multiple(app.menu, MODULE=self.modules[0], FX_MODULE=self.modules[1]),
            patch.object(app, "idle", return_value=True),
            patch.object(app.subprocess, "Popen"),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def interrupt_install(self, point):
        # A separate process bypasses ExitStack, finally clauses and Python cleanup.
        child = r"""
import os, sys
from pathlib import Path
root, point = Path(sys.argv[1]), sys.argv[2]
sys.executable = str(root / 'setup.exe')
import installer.installer as app
app.APP, app.BACK, app.DB = root / 'app', root / 'back', root / 'db'
app.STARTUP = root / 'startup'
app.LINK = app.STARTUP / 'FL Rust Wrapper.lnk'
app.PAYLOAD, app.EXE = root / 'payload', app.APP / 'setup.exe'
app.MODULES = tuple(root / m.name for m in app.MODULES)
app.menu.MODULE, app.menu.FX_MODULE = app.MODULES
app.idle = lambda: True
app.time.strftime = lambda *a: '20261231-000000'
move = os.replace
def interrupt(src, dst):
    if point == 'index' and Path(dst).name == '.Plugins.ini':
        os._exit(73)
    move(src, dst)
    if point == 'gap' and Path(src) == app.MODULES[1]:
        os._exit(73)
    if point == 'published' and Path(dst) == app.MODULES[1]:
        os._exit(73)
os.replace = interrupt
app.install()
"""
        with patch.object(subprocess, "Popen", self.real_popen):
            run = subprocess.run(
                [self.python, "-B", "-c", child, str(self.db.parent), point],
                cwd=Path(__file__).resolve().parents[1],
                env=dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parent)),
                capture_output=True, timeout=20, creationflags=subprocess.CREATE_NO_WINDOW,
            )
        self.assertEqual(run.returncode, 73, run.stderr)

    def test_restore_after_interrupt_in_swap_gap(self):
        self.interrupt_install("gap")
        mod = self.modules[1]
        self.assertFalse(mod.exists())
        self.installer.restore_menu()
        self.assertEqual((mod / "Contents/x86_64-win" / mod.name).read_bytes(), self.originals[mod])
        self.assertFalse(list(self.appdir.glob("pending-*.json")))

    def test_retry_after_interrupted_index_write(self):
        import ctypes
        self.assertTrue(ctypes.windll.kernel32.SetFileAttributesW(str(self.index), 34))
        self.interrupt_install("index")
        self.assertEqual(self.index.read_bytes(), self.original_index)
        self.installer.install()
        self.assertTrue(self.index.stat().st_file_attributes & 2)
        for module in self.modules:
            self.assertEqual(self.index.read_bytes().count(str(module).encode()), 1)
        self.assertFalse(list(self.appdir.glob("pending-*.json")))

    def test_retry_after_interrupted_publish(self):
        self.interrupt_install("published")
        self.installer.install()
        self.assertTrue(all(self.installer.menu.intact(m) for m in self.modules))
        self.assertFalse(list(self.appdir.glob("pending-*.json")))
        self.assertTrue(self.installer.runtime_is_active())

    def test_interrupted_install_blocks_sync_and_preserves_external_changes(self):
        app = self.installer
        self.interrupt_install("published")
        mod = self.modules[1]
        changed = mod / "Contents/x86_64-win" / mod.name
        changed.write_bytes(b"edited")
        with self.assertRaisesRegex(RuntimeError, "прервана"):
            app.sync_menu()
        with self.assertRaisesRegex(ValueError, "changed"):
            app.install()
        self.assertEqual(changed.read_bytes(), b"edited")
        self.assertTrue((app.APP / "pending-install.json").is_file())

    def test_damaged_recovery_backup_never_published(self):
        self.interrupt_install("gap")
        mod = self.modules[1]
        copy = self.appdir / "backup-20261231-000000" / mod.name
        (copy / "Contents/x86_64-win" / mod.name).write_bytes(b"edited")
        with self.assertRaisesRegex(ValueError, "verify recovery"):
            self.installer.restore_menu()
        self.assertFalse(mod.exists())
        self.assertTrue((self.appdir / "pending-install.json").is_file())

    def test_disk_full_writing_registration_keeps_old_index_and_bundles(self):
        import errno
        from bundle_install import atomic_write

        def inject(path, *args, **kwargs):
            if path == self.index:
                with patch("os.fsync", side_effect=OSError(errno.ENOSPC, "disk full")):
                    return atomic_write(path, *args, **kwargs)
            return atomic_write(path, *args, **kwargs)

        with patch.object(self.installer.menu, "atomic_write", side_effect=inject):
            with self.assertRaisesRegex(OSError, "disk full"):
                self.installer.install()
        self.assertEqual(self.index.read_bytes(), self.original_index)
        self.assertFalse(list(self.db.rglob("flrw-*.tmp")))
        for module in self.modules:
            self.assertEqual((module / "Contents/x86_64-win" / module.name).read_bytes(), b"old")
        self.assertFalse((self.appdir / "pending-install.json").exists())

    def test_install_updates_both_bundles_and_registration(self):
        self.installer.install()
        self.assertEqual(self.installer.EXE.read_bytes(), b"test installer")
        self.installer.prepare_runtime()
        self.installer.subprocess.Popen.assert_not_called()
        self.assertFalse(self.installer.LINK.exists())
        self.assertIn(b"FL Rust Wrapper", self.index.read_bytes())
        self.assertTrue((self.appdir / "installed.json").is_file())
        for module in self.modules:
            self.assertTrue((module / "Contents/x86_64-win/fl-wrapper-worker-x86.exe").is_file())

    def test_reject_corrupt_runtime_before_update(self):
        runtime = self.appdir / "setup.exe"
        runtime.parent.mkdir()
        runtime.write_bytes(b"partial")
        with patch.object(self.installer, "EXE", runtime):
            with self.assertRaisesRegex(ValueError, "runtime"):
                self.installer.install()
        self.installer.subprocess.Popen.assert_not_called()
        self.assertEqual(self.index.read_bytes(), self.original_index)
        self.assertEqual(runtime.read_bytes(), b"partial")

    def test_failed_migration_rolls_back_update(self):
        app = self.installer
        with patch.object(app, "retire_watchers", side_effect=OSError("migration failed")):
            with self.assertRaisesRegex(OSError, "migration failed"):
                app.install()
        self.assertFalse(app.LINK.exists())
        self.assertFalse((app.APP / "installed.json").exists())
        self.assertEqual(self.index.read_bytes(), self.original_index)
        for module in self.modules:
            self.assertEqual((module / "Contents/x86_64-win" / module.name).read_bytes(), b"old")

    def test_only_our_previous_shortcuts_are_retired(self):
        app = self.installer
        old = app.STARTUP / "FL Rust Menu.lnk"
        script = r"""
$s = New-Object -ComObject WScript.Shell
$l = $s.CreateShortcut($env:FLRW_LINK)
$l.TargetPath = $env:FLRW_TARGET
$l.Arguments = $env:FLRW_ARGS
$l.Save()
"""
        def guarded(args, *pos, **kwargs):
            self.assertEqual(args[0], "powershell.exe")
            self.assertTrue(Path(kwargs["env"]["FLRW_LINK"]).is_relative_to(self.db.parent))
            return self.real_popen(args, *pos, **kwargs)
        app.subprocess.Popen.side_effect = guarded
        for path, target, args in (
            (old, self.db.parent / "pythonw.exe", f'"{self.db.parent / "menu_watch.pyw"}" "{old}"'),
            (app.LINK, app.APP / "runtime-test/FL-Rust-Wrapper-Setup.exe", "--watch"),
            (app.LINK, self.db.parent / "different.exe", "--watch"),
        ):
            app.subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                env=dict(os.environ, FLRW_LINK=str(path), FLRW_TARGET=str(target), FLRW_ARGS=args),
                creationflags=app.subprocess.CREATE_NO_WINDOW, check=True, timeout=30)
            before = path.read_bytes()
            backup = self.db.parent / "backup"
            app.retire_startup(path, backup)
            if target.name == "different.exe":
                self.assertEqual(path.read_bytes(), before)
            else:
                self.assertFalse(path.exists())
                self.assertEqual((backup / path.name).read_bytes(), before)

    def test_session_cannot_apply_old_plan_after_restore(self):
        app = self.installer
        app.install()
        with patch.object(app.menu, "apply") as apply:
            (app.APP / "active-runtime.txt").unlink()
            self.assertFalse(app.sync_menu())
            apply.assert_not_called()

    def test_session_new_favourite_then_missing_worker(self):
        app = self.installer
        app.install()
        menu = app.menu
        module = self.modules[0]
        binary = module / "Contents/x86_64-win"
        target = self.db.parent / "FL Wrapper Test.vst3"
        target.write_bytes((binary / module.name).read_bytes())
        fields = [(2, bytes(25)), (50, menu.u32(8) + bytes(12)), (52, bytes(range(16))),
                  (54, b"Test"), (55, str(target).encode())]
        body = menu.u32(8) + b"".join(menu.chunk(k, v) for k, v in fields)
        event = b"\xd5" + menu.varint(len(body)) + body
        original = b"FLhd" + bytes(10) + b"FLdt" + menu.u32(len(event)) + event
        path = self.db / "Generators/Odin III.fst"
        path.write_bytes(original)
        planner = menu.auto_plans
        with patch.object(menu, "auto_plans", side_effect=lambda db, back: planner(db, back, self.modules)):
            app.idle.return_value = False
            app.sync_once()
            self.assertEqual(path.read_bytes(), original)
            self.assertFalse((app.APP / "last-sync.txt").exists())
            app.idle.return_value = True
            app.sync_once()
            self.assertEqual(menu.parse(path.read_bytes())[1][52], menu.CID)
            self.assertTrue((app.APP / "last-sync.txt").exists())
            (binary / "fl-wrapper-worker-x86.exe").unlink()
            app.sync_once()
            self.assertEqual(path.read_bytes(), original)
        self.assertEqual((app.BACK / path.name).read_bytes(), original)
        self.assertFalse((app.APP / "sync.log").exists())

    def test_busy_and_running_fl_do_not_change_database(self):
        app = self.installer
        with app.update_lock():
            with self.assertRaisesRegex(RuntimeError, "занят"):
                app.install()
        app.idle.return_value = False
        with self.assertRaisesRegex(ValueError, "Close FL"):
            app.install()
        self.assertEqual(self.index.read_bytes(), self.original_index)
        self.assertFalse(app.LINK.exists())

    def test_rolled_back_menu_restore_keeps_shortcut(self):
        app = self.installer
        app.install()
        with patch.object(app.subprocess, "run"), patch.object(app.menu, "apply", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                app.restore_menu()
        self.assertTrue(app.runtime_is_active())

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

    def test_fresh_install_update_and_restore_in_temporary_profile(self):
        app = self.installer
        for module in self.modules:
            module.rename(module.with_suffix(".old"))
        menu = app.menu
        target = self.db.parent / "FL Wrapper Test.vst3"
        target.write_bytes((app.PAYLOAD / self.modules[0].name / "Contents/x86_64-win" / self.modules[0].name).read_bytes())
        fields = [(2, bytes(25)), (50, menu.u32(8) + bytes(12)), (52, bytes(range(16))),
                  (54, b"Test"), (55, str(target).encode())]
        body = menu.u32(8) + b"".join(menu.chunk(k,v) for k,v in fields)
        event = b"\xd5" + menu.varint(len(body)) + body
        original = b"FLhd" + bytes(10) + b"FLdt" + menu.u32(len(event)) + event
        path = self.db / "Generators/Odin III.fst"
        path.write_bytes(original)
        # No login shortcut or background helper is created by the installer.
        with patch.object(app.time, "strftime", side_effect=["first", "second"]):
            app.install()
            self.assertTrue(app.runtime_is_active())
            self.assertEqual(menu.parse(path.read_bytes())[1][52], menu.CID)
            app.install()
        app.restore_menu()
        self.assertFalse(app.runtime_is_active())
        app.subprocess.Popen.assert_not_called()
        self.assertEqual(path.read_bytes(), original)
        self.assertFalse(app.LINK.exists())
        self.assertTrue(all(menu.intact(m) for m in self.modules))
