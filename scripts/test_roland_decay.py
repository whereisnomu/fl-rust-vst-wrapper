import unittest
from array import array
import xml.etree.ElementTree as ET

from roland_decay import last_window, summarize, windows


class DecayTest(unittest.TestCase):
    def test_windows_stereo_normalization_and_partial_window(self):
        peak, values = windows(array("h", [100, -100, 0, 0, 10, -10, 10, -10, 99, 99]), size=2)
        self.assertEqual(peak, 100)
        self.assertAlmostEqual(values[0], 2 ** -.5)
        self.assertAlmostEqual(values[1], .1)
        self.assertEqual(last_window(values, .2), 0)
        self.assertEqual(last_window(values, .8), -1)

    def test_silence_and_bad_input(self):
        self.assertEqual(windows(array("h", [0, 0]), size=1), (0, [0.0]))
        with self.assertRaises(ValueError):
            windows(array("h", [1]), size=1)

    def test_summary_pairs_routes_by_name_and_rejects_bad_windows(self):
        root = ET.Element("decay", window_frames="4410")
        case = ET.SubElement(root, "case", name="one")
        ET.SubElement(case, "run", mode="wrapped", rms_1s_to_2s=",".join(["0"] * 5 + ["0.2"] * 5))
        ET.SubElement(case, "run", mode="stock", rms_1s_to_2s=",".join(["0"] * 5 + ["0.1"] * 5))
        summary = summarize(root)
        self.assertEqual(summary.find("pair").get("difference"), "0.100000")
        self.assertEqual(summary.find("range[@mode='stock']").get("mean"), "0.100000")
        case[0].set("rms_1s_to_2s", ",".join(["nan"] * 10))
        with self.assertRaises(ValueError):
            summarize(root)


if __name__ == "__main__":
    unittest.main()
