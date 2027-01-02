from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from gui_batch import checkpoint, matrix, dashboard, main, summary, worker_bits, check, ordered_checks
from vendor_view import recovery

IDLE = ("idle_stage=hide capture=free responsive_windows=2\n"
        "idle_stage=remove capture=free responsive_windows=1\n")


class GuiCheckpointTests(unittest.TestCase):
    def test_recovery_timeout_is_reported_instead_of_losing_the_run(self):
        timeout = subprocess.TimeoutExpired("probe", 35)
        with patch.object(Path, "resolve", return_value=Path(__file__)), patch.object(
            matrix, "invoke", side_effect=timeout
        ):
            case = recovery("probe", {"target": "fixture", "cid": "0" * 32})
        self.assertEqual(case.get("status"), "timeout")
        self.assertEqual(case.get("name"), "fixture-recovery")

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "gui-check.xml"
        self.attrs = dict(skip_native="True", fingerprint="first")
        self.items = [ET.Element("plugin", entry=entry, name="Test", cid="", format="VST2")
                      for entry in ("Effects/Test.fst", "Installed/Test.fst")]
        root = checkpoint(self.path, self.attrs, self.items, False)
        ET.SubElement(root, "plugin", **self.items[0].attrib, status="timeout")
        matrix.save(root, self.path)

    def test_resume_keeps_failures_and_distinguishes_same_name(self):
        resumed = checkpoint(self.path, self.attrs, self.items, True)
        self.assertEqual(resumed[0].get("status"), "timeout")
        self.assertEqual(len(resumed), 1)
        with self.assertRaises(FileExistsError):
            checkpoint(self.path, self.attrs, self.items, False)

    def test_resume_rejects_unproven_success(self):
        for status in ("pass", "parameter_ui"):
            report = ET.parse(self.path).getroot()
            report[0].set("status", status)
            report[0].text = IDLE * 2
            matrix.save(report, self.path)
            with self.assertRaises(ValueError):
                checkpoint(self.path, self.attrs, self.items, True)

    def test_controller_regression_requires_all_original_editors(self):
        inventory = self.path.with_name("inventory.xml")
        root = ET.Element("wrapper_batch")
        rows = Path(__file__).with_name("controller_regression.txt").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(rows), 34)
        for row in rows:
            cid, name = row.split(maxsplit=1)
            ET.SubElement(root, "plugin", cid=cid, name=name, format="VST3", entry=cid)
        matrix.save(root, inventory)
        def run(filename, *extra):
            argv = ["gui_batch", "--dist", "--controller-regression", str(inventory),
                    str(self.path.with_name(filename)), *extra]
            with patch("sys.argv", argv), patch("builtins.print"), patch("sys.stderr"):
                return main()
        with patch("gui_batch.metadata", return_value={"skip_native": "False"}), \
             patch("gui_batch.check", return_value=("pass", "")) as check:
            with self.assertRaises(SystemExit):
                run("controllers.xml", "--skip-native")
            check.assert_not_called()
            self.assertEqual(run("original.xml"), 0)
            self.assertEqual(check.call_count, 34)
            check.side_effect = [("pass", "")] * 33 + [("parameter_ui", "")]
            self.assertEqual(run("panel.xml"), 1)
            root.remove(root[-1])
            matrix.save(root, inventory)
            with self.assertRaises(SystemExit):
                run("controllers.xml")
            self.assertEqual(check.call_count, 68)

    def test_parallel_modules_keep_order_and_exclude_same_module(self):
        import threading
        gate = threading.Barrier(2, timeout=5)
        busy = threading.Lock()
        plugins = [ET.Element("plugin", target=t, name=str(i))
                   for i, t in enumerate(["first", "first", "second"])]

        def fake(plugin, *_):
            if plugin.get("target") == "first":
                self.assertTrue(busy.acquire(blocking=False))
                try:
                    if plugin.get("name") == "0":
                        gate.wait()
                finally:
                    busy.release()
            else:
                gate.wait()
            return "pass", plugin.get("name")

        with patch("gui_batch.check", side_effect=fake):
            result = list(ordered_checks(plugins, None, False, False, 3))
        self.assertEqual(result, [(p, ("pass", str(i))) for i, p in enumerate(plugins)])

    def test_bad_inventory_or_environment_cannot_reuse_results(self):
        for items in (list(reversed(self.items)), [self.items[0]] * 2):
            with self.assertRaises(ValueError):
                checkpoint(self.path, self.attrs, items, True)
        with self.assertRaises(ValueError):
            checkpoint(self.path, dict(self.attrs, fingerprint="other"), self.items, True)

    def test_policy_exclusions_cannot_mask_failures(self):
        report = ET.parse(self.path).getroot()
        report[0].set("status", "native_menu")
        matrix.save(report, self.path)
        with self.assertRaises(ValueError):
            checkpoint(self.path, self.attrs, self.items, True)

    def test_dashboard_keeps_duplicates_and_omits_local_paths(self):
        gui = ET.Element("gui_checks")
        for item, status in zip(self.items, ("timeout", "pass")):
            item.attrib.update(name="<Demo>", outcome="silent", target="private-file")
            ET.SubElement(item, "rust", status="silent", detail="private-log")
            ET.SubElement(gui, "plugin", **item.attrib, status=status)
        page = dashboard(self.items, gui)
        self.assertEqual(page.count("&lt;Demo&gt;"), 2)
        self.assertNotIn("private-", page)
        self.assertIn("Тайм-аут", page)
        with self.assertRaises(ValueError):
            dashboard(self.items[::-1], gui)
        with self.assertRaises(ValueError):
            dashboard(self.items, gui[:1])

    def test_visible_is_insufficient_without_input_checks(self):
        plugin = ET.Element("plugin", kind="effect", target="dummy", cid="")
        log = "".join("visible_child=240x240\n" * 2 + IDLE +
                      f"compact_cycle={index} hide_show_remove=ok\n" for index in range(2))
        log += "packaged_editor_probe=ok\n"
        with patch.dict("os.environ", {"FL_WRAPPER_WORKER": "wrong.exe", "FL_PROBE_DPI": "1"}), \
                patch("gui_batch.matrix.invoke", return_value=(0, log)) as invoke:
            self.assertEqual(check(plugin, self.path.parent, False)[0], "pass")
            self.assertNotIn("FL_WRAPPER_WORKER", invoke.call_args.args[1])
            self.assertEqual(invoke.call_args.args[1]["FL_PROBE_DPI"], "1")
            for old, new in (("capture=free", "capture=busy"), ("idle_stage=hide", "idle_stage=remove"),
                             ("windows=1", "windows=0"), ("packaged_editor_probe=ok", ""), (IDLE, "")):
                invoke.return_value = (0, log.replace(old, new, 1))
                self.assertEqual(check(plugin, self.path.parent, False)[0], "unconfirmed")

    def test_summary_excludes_private_fields_and_detects_32_bit_binary(self):
        target = self.path.with_name("Test.dll")
        target.write_bytes(b"MZ" + bytes(58) + (64).to_bytes(4, "little") + b"PE\0\0\x4c\x01")
        audio = ET.Element("wrapper_batch", version="2", fingerprint="audio", rate="48000", block="128")
        gui = ET.Element("gui_checks", bundles="installed", fingerprint="gui")
        for item in self.items:
            item.attrib.update(kind="effect", target=str(target), outcome="signal")
            ET.SubElement(item, "rust", status="signal", detail="private-log", first_signal_frame="111")
            audio.append(item)
            ET.SubElement(gui, "plugin", **item.attrib, status="pass").text = "private-log\n" + IDLE * 2
        report = summary(audio, gui, "abc")
        self.assertEqual(report[0].get("idle_responses"), "2,1,2,1")
        gui[0].text = IDLE
        with self.assertRaises(ValueError):
            summary(audio, gui, "abc")
        raw = ET.tostring(report, encoding="unicode")
        self.assertNotIn("private-", raw)
        self.assertNotIn("Test.dll", raw)
        self.assertNotIn("Test.fst", raw)
        self.assertEqual(report[0].get("worker_bits"), "32")
        self.assertEqual(report[1].get("first_signal_frame"), "111")
        self.assertEqual([x.get("source") for x in report], ["favourite", "Installed"])
        gui.set("bundles", "dist")
        with self.assertRaises(ValueError):
            summary(audio, gui, "abc")
        target.write_bytes(b"partial")
        with self.assertRaises(ValueError):
            worker_bits(target)
