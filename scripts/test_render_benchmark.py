from pathlib import Path
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

import render_benchmark as bench


class RenderBenchTests(unittest.TestCase):
    def test_missing_fixtures_reported_before_launch(self):
        with patch.object(Path, "is_file", lambda path: "FL Wrapper Test" not in path.name):
            with self.assertRaises(FileNotFoundError) as err:
                bench.check_inputs(Path("VST3"))
        for name in ("FL Wrapper Test.vst3", "FL Wrapper Test Effect.vst3"):
            self.assertIn(name, str(err.exception))

    def test_repeated_rows_cannot_count_as_six_runs(self):
        root = ET.Element("render")
        for mode in ["native", "rust"] * 3:
            ET.SubElement(root, "run", mode=mode, index="0")
        with patch.object(ET, "parse", return_value=ET.ElementTree(root)):
            with self.assertRaisesRegex(ValueError, "independent"):
                bench.validate(None, Path("unused"))
