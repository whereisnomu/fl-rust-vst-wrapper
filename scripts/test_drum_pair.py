import io
import struct
import unittest
import wave
import xml.etree.ElementTree as ET

import drum_pair as drums
from check_fl_session import audio_summary


class DrumPairTests(unittest.TestCase):
    def test_lab_score(self):
        data = drums.score()
        self.assertEqual(data[:3], bytes([224, 192, 1]))
        self.assertEqual(len(data), 3 + 8 * 24)
        for i in range(8):
            note = data[3+i*24:3+(i+1)*24]
            self.assertEqual(struct.unpack_from("<I4xI", note), (48 * i, 24))
            self.assertEqual(note[12], (36, 38, 42, 46)[i % 4])
            self.assertEqual((note[19], note[21]), (9 if i >= 4 else 0, 100))

    def test_reject_substitute_template(self):
        with self.assertRaisesRegex(ValueError, "lab tone"):
            drums.make_project(bytes(2000), b"", "TR-808")

    def test_diagnostic_silence_never_passes_default_check(self):
        stream = io.BytesIO()
        with wave.open(stream, "wb") as w:
            w.setparams((2, 2, 44100, 0, "NONE", ""))
            w.writeframes(bytes(40))
        stream.seek(0)
        with self.assertRaisesRegex(ValueError, "Silent export"):
            audio_summary(stream)
        stream.seek(0)
        self.assertEqual(audio_summary(stream, allow_silence=True)["frames"], "10")

    def test_windows_and_onset(self):
        pair = ET.Element("case", name="TR-707")
        track = ([0, -100] + [0] * 18898) * 8
        ET.SubElement(pair, "stock", **drums.measure(track))
        row = ET.SubElement(pair, "wrapped", **drums.measure([0]*20 + track))
        drums.check_pair(pair)
        for bad in ([0]*882 + track, track[:-18900], [0]*len(track), [1]*len(track)):
            row.attrib.update(drums.measure(bad))
            with self.assertRaises(ValueError):
                drums.check_pair(pair)
