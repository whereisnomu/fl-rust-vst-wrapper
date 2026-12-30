import unittest
from timing_summary import phases


class TimingTests(unittest.TestCase):
    def test_wait_inside_export(self):
        sample = phases(0, 1, 6, 8, 4)
        self.assertEqual(sample["to_offline_ready"] + sample["after_ready"], 6)
        self.assertEqual(sample["cycle"], 8)

    def test_no_native_ready_claim(self):
        self.assertNotIn("to_offline_ready", phases(0, 1, 4, 5))

    def test_misaligned_trace(self):
        for stamp in (0, 7):
            with self.assertRaises(ValueError):
                phases(0, 1, 4, 5, stamp)
