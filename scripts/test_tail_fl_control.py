"""The FL tail experiment must not accept a missing or wrong test route."""
import importlib.util
from pathlib import Path
import tempfile
import unittest
import wave

spec = importlib.util.spec_from_file_location("tail_fl_control", Path(__file__).with_name("tail-fl-control.py"))
control = importlib.util.module_from_spec(spec)
spec.loader.exec_module(control)
import tail_effect_fl as pair


class VerifyControl(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.binary = root / "wrapper.vst3"
        self.wav = root / "control.wav"
        self.trace = root / "trace.log"
        self.modules = {str(self.binary.resolve())}
        self.write_wav(b"\x01\x00\x01\x00")
        self.trace.write_text("module=FL Wrapper Test instance=1 phase=tail_samples_8192\n", encoding="utf-8")

    def write_wav(self, pcm):
        with wave.open(str(self.wav), "wb") as audio:
            audio.setnchannels(2)
            audio.setframerate(44100)
            audio.setsampwidth(2)
            audio.writeframes(pcm)

    def verify(self):
        control.verify_control(self.binary, self.modules, self.wav, self.trace, 8192)

    def test_correct_route(self):
        self.verify()

    def test_wrong_module_is_rejected(self):
        self.modules = {str(self.binary.parent / "installed.vst3")}
        with self.assertRaisesRegex(RuntimeError, "local wrapper"):
            self.verify()

    def test_silence_is_rejected(self):
        self.write_wav(bytes(8))
        with self.assertRaisesRegex(RuntimeError, "silence"):
            self.verify()

    def test_wrong_tail_is_rejected(self):
        self.trace.write_text("module=FL Wrapper Test instance=1 phase=tail_samples_0\n", encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "fixture tail"):
            self.verify()

    def test_changed_state_control_rejects_silence_or_unchanged(self):
        fmt = (2, 2, 44100, 1, "NONE", "not compressed")
        baseline = (fmt, b"\x01\x00\x01\x00")
        pair.verify_changed_control((fmt, b"\x02\x00\x02\x00"), baseline)
        for render in (baseline, (fmt, bytes(4)), ((1, 2, 44100, 2, "NONE", "not compressed"), b"\x02\x00\x02\x00")):
            with self.subTest(render=render), self.assertRaises(ValueError):
                pair.verify_changed_control(render, baseline)


if __name__ == "__main__":
    unittest.main()
