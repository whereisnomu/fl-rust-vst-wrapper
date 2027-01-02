import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import wrapper_batch as batch


class WrapperBatchTests(unittest.TestCase):
    def test_audio_checkpoint_rejects_mixed_versions_duplicates_and_inconsistent_status(self):
        attrs = dict(version="2", fingerprint="initial")
        root = ET.Element("wrapper_batch", attrs)
        item = dict(name="Test", entry="test")
        plugin = ET.SubElement(root, "plugin", **item, outcome="timeout")
        result = ET.SubElement(plugin, "rust", status="timeout")
        batch.validate_checkpoint(root, attrs, [item])
        with self.assertRaises(ValueError):
            batch.validate_checkpoint(root, dict(attrs, fingerprint="updated"), [item])
        result.set("status", "signal")
        with self.assertRaises(ValueError):
            batch.validate_checkpoint(root, attrs, [item])
        result.set("status", "timeout")
        root.append(plugin)
        with self.assertRaises(ValueError):
            batch.validate_checkpoint(root, attrs, [item])

    def test_fingerprint_covers_probe_worker_and_vst_contents(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            probe = directory / "fl-probe.exe"
            target = directory / "Test.dll"
            module = directory / "FL Rust Wrapper.vst3"
            module.mkdir()
            worker = module / "fl-wrapper-worker.exe"
            items = [dict(entry="example", kind="instrument", target=str(target))]
            files = [probe, target, worker]
            for path in files:
                path.write_bytes(b"before")
            with patch.object(batch.matrix, "PROBE", probe), patch.object(batch.matrix.menu, "MODULE", module):
                initial = batch.fingerprint(items)
                for path in files:
                    path.write_bytes(b"after!")
                    self.assertNotEqual(batch.fingerprint(items), initial)
                    path.write_bytes(b"before")
                self.assertEqual(batch.fingerprint(items), initial)

    def test_only_rust_route(self):
        item = {"name": "Example", "entry": "Effects/Example.fst"}
        with patch.object(batch.matrix, "run", return_value={"status": "signal"}) as run:
            node = batch.check(item, 35)
        run.assert_called_once_with(item, "rust", 35)
        self.assertEqual(node.get("outcome"), "signal")
        self.assertIsNotNone(node.find("rust"))
        self.assertIsNone(node.find("direct"))

    def test_failure_preserved(self):
        with patch.object(batch.matrix, "run", return_value={"status": "timeout"}):
            self.assertEqual(batch.check({"name": "Example"}, 1).get("outcome"), "timeout")


if __name__ == "__main__":
    unittest.main()
