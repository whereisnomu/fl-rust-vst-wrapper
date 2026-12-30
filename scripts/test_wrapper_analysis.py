"""Tests for reading live wrapper analysis traces."""
import io
import unittest

from read_wrapper_analysis import latest_records, parse_line, tail_lines

LINE = ("unix_us=123 pid=42 trace=3 elapsed_ms=10.500 "
        "analysis_v1 module=instrument enabled=true frames=128 "
        "peak_l=0.500000000 peak_r=0.250000000 rms_l=0.300000000 "
        "rms_r=0.100000000 dropped_blocks=0 invalid_samples=0")


class AnalysisTests(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse_line(LINE)["frames"], "128")
        self.assertIsNone(parse_line(LINE + " extra"))
        self.assertIsNone(parse_line(LINE.replace("10.500", "1..2")))

    def test_tail_discards_partial_lines(self):
        stream = io.BytesIO(b"first\nsecond\nthird\npartial")
        self.assertEqual(tail_lines(stream, 20), ["second", "third"])
        self.assertEqual(tail_lines(stream, 18), ["third"])
        self.assertEqual(tail_lines(stream, 100), ["first", "second", "third"])
        self.assertEqual(tail_lines(stream, 3), [])

    def test_latest_and_filters(self):
        newer = LINE.replace("frames=128", "frames=256")
        other = LINE.replace("pid=42", "pid=43")
        self.assertEqual(len(latest_records([LINE, newer, other])), 2)
        records = latest_records([LINE, newer, other], pid=42, module="instrument", trace=3)
        self.assertEqual(records[0]["frames"], "256")
        self.assertEqual(latest_records([LINE], module="effect"), [])


if __name__ == "__main__":
    unittest.main()
