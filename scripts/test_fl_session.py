import unittest
import hashlib
import io
import wave
import xml.etree.ElementTree as ET

from check_fl_session import audio_summary, verify, verify_faults


class SessionChecks(unittest.TestCase):
    def test_masked_error_and_expected_timeout(self):
        fault = ET.Element("export_failure", pid="19", instance="abc0123456789def",
                           attempt="1", revision="2", frame="0", plugin="Sample.vst3",
                           error="load_failed")
        verify_faults([], 19)
        with self.assertRaisesRegex(ValueError, "abc0123456789def.*load_failed"):
            verify_faults([fault], 19)
        for invalid in ([], [fault], [fault, fault]):
            with self.assertRaises(ValueError):
                verify_faults(invalid, 19, expected="timeout")
        fault.set("error", "timeout")
        verify_faults([fault], 19, expected="timeout")
        for key, bad in (("pid", "18"), ("attempt", "0"), ("revision", ""),
                         ("instance", "0"), ("frame", "-1"), ("plugin", "C:/bad")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                verify_faults([ET.Element(fault.tag, fault.attrib | {key: bad})], 19, expected="timeout")

    def test_negative_export_requires_helper_and_cleanup_but_no_load(self):
        verify(True, True, False, True, set(), False, expect_load_failure=True)
        for observed, changed, loaded in ((False, True, False), (True, False, False), (True, True, True)):
            with self.assertRaises(ValueError):
                verify(True, observed, False, changed, set(), loaded, expect_load_failure=True)

    def test_silent_truncated_and_multiblock_exports(self):
        def encode(width, data):
            out = io.BytesIO()
            with wave.open(out, "wb") as stream:
                stream.setparams((2, width, 44100, 0, "NONE", "not compressed"))
                stream.writeframes(data)
            return out.getvalue()
        for width, silence in ((1, b"\x80"), (2, b"\x00")):
            with self.assertRaisesRegex(ValueError, "Silent"):
                audio_summary(io.BytesIO(encode(width, silence * 256)))
        pcm = bytes(4 * 65536) + b"\x05\0\x04\0"
        blob = encode(2, pcm)
        with self.assertRaisesRegex(ValueError, "truncated"):
            audio_summary(io.BytesIO(blob[:-1]))
        result = audio_summary(io.BytesIO(blob))
        self.assertEqual(result["pcm_sha256"], hashlib.sha256(pcm).hexdigest())
        self.assertEqual(result["frames"], "65537")

    def test_expected_lifecycle(self):
        for wrapped in (True, False):
            verify(wrapped, wrapped, False, wrapped, set(), wrapped)

    def test_detect_missed_sync_early_sync_missing_helper_and_orphans(self):
        for expected in (True, False):
            for index in range(5):
                values = [expected, False, expected, set(), expected]
                values[index] = not values[index]
                with self.subTest(wrapped=expected, index=index), self.assertRaises(ValueError):
                    verify(expected, *values)
