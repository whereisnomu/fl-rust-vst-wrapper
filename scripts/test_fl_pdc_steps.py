import unittest
import tempfile
from pathlib import Path

from analyze_fl_pdc_steps import analyze, onset_groups
from test_fixture_capture import make_capture


class StepTests(unittest.TestCase):
    def test_coincident(self):
        self.assertEqual(onset_groups([0, 0, 0.5, 0.5, 0.5, 0.5, 0], 1, -0.5, 2),
                         [("coincident", 2, None)])

    def test_onset_at_first_frame(self):
        self.assertEqual(onset_groups([1, 1, 0.5, 0.5, 0.5, 0.5, 0], 1, -0.5, 2),
                         [("split", 0, 2)])

    def test_split_both_orders(self):
        self.assertEqual(onset_groups([0, 1, 1, 0.5, 0.5, 0.5, 0.5, 0], 1, -0.5, 2),
                         [("split", 1, 2)])
        self.assertEqual(onset_groups([0, -0.5, -0.5, 0.5, 0.5, 0.5, 0.5, 0], 1, -0.5, 2),
                         [("split", 3, -2)])

    def test_unrelated_steps_and_invalid_inputs(self):
        self.assertEqual(onset_groups([0, 0.2, 0, 0.1], 1, -0.5, 2), [])
        with self.assertRaises(ValueError):
            onset_groups([0], 1, -0.5, 0)

    def test_pcm_capture_files_measure_known_split(self):
        def capture(signal):
            return make_capture([(int(x * 2147483648), int(x * 2147483648)) for x in signal])

        direct = [0] * 2 + [0.25] * 12 + [0] * 12
        wrapped = [0] * 5 + [-0.125] * 12 + [0] * 9
        mixed = [a + b for a, b in zip(direct, wrapped)]
        with tempfile.TemporaryDirectory() as directory:
            paths = [Path(directory) / name for name in ("direct.wav", "wrapped.wav", "mixed.wav")]
            for path, signal in zip(paths, (direct, wrapped, mixed)):
                path.write_bytes(capture(signal))
            root = analyze(*paths, max_gap=4)
        self.assertEqual(root.get("observation"), "split")
        self.assertEqual(root.find("onset").get("wrapped_minus_direct_frames"), "3")


if __name__ == "__main__":
    unittest.main()
