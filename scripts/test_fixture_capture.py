import struct
import tempfile
import unittest
from pathlib import Path

from analyze_fixture_capture import analyze, capture_metadata
from analyze_fl_markers import read_stereo


def make_capture(samples, dropped=0, recorded=None):
    def chunk(tag, data):
        return tag + struct.pack("<I", len(data)) + data + (b"\0" if len(data) % 2 else b"")

    pcm = b"".join(struct.pack("<ii", left, right) for left, right in samples)
    fmt = struct.pack("<HHIIHH", 1, 2, 48000, 48000 * 8, 8, 32)
    metadata = struct.pack("<QQ", dropped, len(samples) if recorded is None else recorded)
    body = b"WAVE" + chunk(b"fmt ", fmt) + chunk(b"data", pcm) + chunk(b"flcp", metadata)
    return b"RIFF" + struct.pack("<I", len(body)) + body


class FixtureCaptureTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "fl-fixture-capture.wav"

    def test_pcm_and_edge_analysis(self):
        self.path.write_bytes(make_capture([(0, 0), (1 << 29, -(1 << 28)), (0, 0)]))
        root = analyze(self.path)
        self.assertEqual(root.get("frames"), "3")
        self.assertEqual(root.get("peak_left"), "0.25")
        self.assertEqual(root.get("edge_count"), "4")
        rate, left, right = read_stereo(self.path)
        self.assertEqual(rate, 48000)
        self.assertEqual(list(left), [0, 0.25, 0])
        self.assertEqual(list(right), [0, -0.125, 0])

    def test_reject_dropped_or_mismatched_frames(self):
        for data in (make_capture([(0, 0)], dropped=1),
                     make_capture([(0, 0)], recorded=2)):
            with self.subTest(data=data):
                self.path.write_bytes(data)
                with self.assertRaises(ValueError):
                    analyze(self.path)
                with self.assertRaises(ValueError):
                    read_stereo(self.path)

    def test_reject_unfinished_or_truncated(self):
        for data in (bytes(44), make_capture([(0, 0)])[:-1]):
            with self.subTest(data=data):
                self.path.write_bytes(data)
                with self.assertRaises(ValueError):
                    capture_metadata(self.path)

    def test_edge_limit_reports_truncation(self):
        self.path.write_bytes(make_capture([((1 << 29) if i % 2 else 0, 0)
                                            for i in range(140)]))
        root = analyze(self.path)
        self.assertEqual(root.get("edge_count"), "139")
        self.assertEqual(root.get("edges_truncated"), "true")
        self.assertEqual(len(root.findall("edge")), 128)


if __name__ == "__main__":
    unittest.main()
