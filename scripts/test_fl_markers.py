import unittest

from analyze_fl_markers import edges, signed_median


class MarkerTests(unittest.TestCase):
    def test_edges_ignore_small_changes(self):
        changes = edges([0, 0.00001, 0.5, 0.5, 0])
        self.assertEqual([i for i, _ in changes], [2, 4])
        self.assertAlmostEqual(signed_median(changes, False), -0.5)

    def test_missing_marker_is_an_error(self):
        with self.assertRaises(ValueError):
            signed_median([(1, 0.5)], False)

    def test_initial_sample_is_an_edge(self):
        self.assertEqual(edges([0.5, 0.5, 0]), [(0, 0.5), (2, -0.5)])


if __name__ == "__main__":
    unittest.main()
