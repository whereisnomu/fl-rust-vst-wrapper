import json
from pathlib import Path
import tempfile
import unittest
import wave

import wav_cache as cache


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.project = self.root / "test.flp"
        self.fl = self.root / "fl.exe"
        self.dep = self.root / "sample.bin"
        for path in (self.project, self.fl, self.dep):
            path.write_bytes(b"version one")
        self.manifest = self.root / "manifest.json"
        self.data = dict(schema=1, allow_replay=True, project=self.project.name,
                         dependencies=[self.dep.name], settings={"format": "pcm16"})
        self.manifest.write_text(json.dumps(self.data), encoding="utf-8")
        self.wav = self.root / "source.wav"
        with wave.open(str(self.wav), "wb") as audio:
            audio.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
            audio.writeframes(b"\x01\x00\x02\x00" * 100)
        self.directory = self.root / "cache"

    def key(self):
        return cache.load_manifest(self.manifest, self.fl)[0]

    def test_roundtrip_and_no_overwrite(self):
        key = self.key()
        self.assertFalse(cache.restore(self.directory, key, self.root / "out.wav"))
        cache.store(self.directory, key, self.wav)
        output = self.root / "out.wav"
        self.assertTrue(cache.restore(self.directory, key, output))
        self.assertEqual(output.read_bytes(), self.wav.read_bytes())
        with self.assertRaises(FileExistsError):
            cache.restore(self.directory, key, output)

    def test_invalidation(self):
        key = self.key()
        for file in (self.project, self.fl, self.dep):
            file.write_bytes(b"version two")
            self.assertNotEqual(key, self.key())
            file.write_bytes(b"version one")
        self.data["settings"]["format"] = "float"
        self.manifest.write_text(json.dumps(self.data), encoding="utf-8")
        self.assertNotEqual(key, self.key())

    def test_corruption_and_consent(self):
        key = self.key()
        entry = cache.store(self.directory, key, self.wav)
        (entry / "audio.wav").write_bytes(b"bad")
        with self.assertRaises(ValueError):
            cache.restore(self.directory, key, self.root / "out.wav")
        self.data["allow_replay"] = False
        self.manifest.write_text(json.dumps(self.data), encoding="utf-8")
        with self.assertRaises(ValueError):
            self.key()

    def test_truncated_wav_is_rejected(self):
        self.wav.write_bytes(self.wav.read_bytes()[:-8])
        with self.assertRaises(ValueError):
            cache.store(self.directory, self.key(), self.wav)

    def test_metadata_index_matches_strict_and_invalidates(self):
        index = self.root / "file-index.sqlite3"
        self.assertEqual(self.key(), cache.load_manifest(self.manifest, self.fl, index)[0])
        self.assertEqual(self.key(), cache.load_manifest(self.manifest, self.fl, index)[0])
        self.dep.write_bytes(b"changed dependency with a different size")
        self.assertEqual(self.key(), cache.load_manifest(self.manifest, self.fl, index)[0])


if __name__ == "__main__":
    unittest.main()
