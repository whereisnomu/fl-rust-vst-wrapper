import json
from pathlib import Path
import struct
import tempfile
import threading
import unittest
import wave

import server
import fl_bridge


class FakeTransport:
    playing = False

    def start(self):
        self.playing = True

    def stop(self):
        self.playing = False

    def isPlaying(self):
        return self.playing


class ControlTests(unittest.TestCase):
    def test_wav_metrics(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "signal.wav"
            with wave.open(str(path), "wb") as w:
                w.setparams((2, 2, 48000, 0, "NONE", "not compressed"))
                w.writeframes(struct.pack("<hhhh", 16384, -32768, -16384, 0))
            result = server.analyze_wav(d, "signal.wav")
            self.assertEqual(result["frames"], 2)
            self.assertAlmostEqual(result["channels"][0]["rms_dbfs"], -6.021, places=3)
            self.assertEqual(result["channels"][1]["full_scale_samples"], 1)
            with self.assertRaises((ValueError, FileNotFoundError)):
                server.analyze_wav(d, "../outside.wav")

    def test_silence_and_bad_input(self):
        with tempfile.TemporaryDirectory() as d:
            with wave.open(str(Path(d) / "silence.wav"), "wb") as w:
                w.setparams((1, 1, 8000, 0, "NONE", "not compressed"))
                w.writeframes(bytes([128] * 8))
            self.assertIsNone(server.analyze_wav(d, "silence.wav")["channels"][0]["peak_dbfs"])
            with self.assertRaises(ValueError):
                server.analyze_wav(d, str(Path(d) / "silence.wav"))
            (Path(d) / "bad.wav").write_bytes(b"bad")
            with self.assertRaises((wave.Error, EOFError)):
                server.analyze_wav(d, "bad.wav")

    def test_bridge_roundtrip_and_permissions(self):
        with tempfile.TemporaryDirectory() as d:
            transport = FakeTransport()
            done = threading.Event()
            def worker():
                while not done.is_set():
                    fl_bridge.poll(d, transport)
                    done.wait(0.01)
            t = threading.Thread(target=worker)
            t.start()
            try:
                self.assertFalse(server.bridge_call(d, "status")["playing"])
                with self.assertRaises(ValueError):
                    server.bridge_call(d, "play")
                self.assertTrue(server.bridge_call(d, "play", True)["playing"])
                self.assertFalse(server.bridge_call(d, "stop", True)["playing"])
            finally:
                done.set()
                t.join()

    def test_timeout_removes_pending_request(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(TimeoutError):
                server.bridge_call(d, "status", timeout=0.1)
            self.assertFalse((Path(d) / "request.json").exists())
            self.assertFalse((Path(d) / "client.lock").exists())

    def test_unknown_action_does_not_execute(self):
        with tempfile.TemporaryDirectory() as d:
            token = "a" * 32
            (Path(d) / "request.json").write_text(json.dumps({"id": token, "action": "record"}))
            transport = FakeTransport()
            fl_bridge.poll(d, transport)
            self.assertFalse(json.loads((Path(d) / "response.json").read_text())["ok"])
            self.assertFalse(transport.playing)


if __name__ == "__main__":
    unittest.main()
