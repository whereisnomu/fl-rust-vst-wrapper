"""Tests for XML record validation."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from validate_project_xml import RECORDS, validate


class ValidationTests(unittest.TestCase):
    def test_project_records(self):
        self.assertEqual(validate(Path(__file__).resolve().parents[1]), [])

    def test_invalid_records_and_links(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            for name, tag in RECORDS.items():
                (root / name).write_text(
                    f'<{tag} version="1"><title>Test</title>'
                    f'<link href="missing.xml">Missing</link></{tag}>', encoding="utf-8"
                )
            self.assertEqual(len(validate(root)), len(RECORDS))
            (root / "GOAL.xml").write_text("<goal>", encoding="utf-8")
            self.assertEqual(len(validate(root)), len(RECORDS))


if __name__ == "__main__":
    unittest.main()
