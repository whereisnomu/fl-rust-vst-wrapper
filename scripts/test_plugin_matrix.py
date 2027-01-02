import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch
import plugin_matrix as m


class Matrix(unittest.TestCase):
    @unittest.skipUnless(m.os.name == "nt", "Windows sharing semantics")
    def test_checkpoint_reader_releases_after_first_replace(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "checkpoint.xml"
            path.write_bytes(b"<previous/>")
            with path.open("rb") as reader:
                def release_reader(delay):
                    self.assertGreater(delay, 0)
                    self.assertEqual(reader.read(), b"<previous/>")
                    reader.close()

                with patch.object(m.time, "sleep", side_effect=release_reader) as wait:
                    m.save(m.ET.Element("next"), path)
                wait.assert_called_once()
            self.assertEqual(m.ET.parse(path).getroot().tag, "next")

    def test_checkpoint_does_not_remove_another_writers_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "checkpoint.xml"
            tmp = path.with_name("checkpoint.xml.tmp")
            tmp.write_bytes(b"busy")
            with self.assertRaises(FileExistsError):
                m.save(m.ET.Element("next"), path)
            self.assertEqual(tmp.read_bytes(), b"busy")
            self.assertFalse(path.exists())

    def test_checkpoint_retries_windows_file_contention(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "checkpoint.xml"
            path.write_bytes(b"<previous/>")
            replace = m.os.replace
            calls = []

            def busy(src, dst):
                calls.append(dst)
                if len(calls) < 3:
                    raise PermissionError("busy")
                replace(src, dst)

            with patch.object(m.os, "replace", busy), patch.object(m.time, "sleep"):
                m.save(m.ET.Element("next"), path)
            self.assertEqual(len(calls), 3)
            self.assertEqual(m.ET.parse(path).getroot().tag, "next")
            with patch.object(m.os, "replace", side_effect=PermissionError), patch.object(m.time, "sleep"):
                with self.assertRaises(PermissionError):
                    m.save(m.ET.Element("lost"), path)
            self.assertEqual(m.ET.parse(path).getroot().tag, "next")
            self.assertEqual(list(path.parent.iterdir()), [path])

    def setUp(self):
        self.log="load_ms=50 status=Running first_signal_wall_ms=123.4 peak=0.25 final_status=Stopped"
        self.ready="inner_ready_ms=100 "

    def test_requires_inner_worker(self):
        self.assertEqual(m.classify(0,self.log,"",True)["status"],"incomplete")
        self.assertEqual(m.classify(0,self.ready+self.log,"load_ready pid=9",True)["status"],"signal")

    def test_worker_failure_overrides_audio(self):
        result=m.classify(0,self.ready+self.log,"load_ready pid=9 worker_failed",True)
        self.assertEqual(result["status"],"error")

    def test_first_signal_frame(self):
        result=m.classify(0,self.log+" first_signal_frame=Some(321)","",False)
        self.assertEqual(result["first_signal_frame"],"321")
        self.assertNotIn("first_signal_frame",m.classify(0,self.log+" first_signal_frame=None","",False))

    def test_silence_is_not_crash(self):
        result=m.classify(0,self.log.replace("123.4","-1.000"),"",False)
        self.assertEqual(result["status"],"silent")

    def test_exit_failure(self):
        self.assertEqual(m.classify(1,self.log,"",False)["status"],"error")

    def test_route_difference(self):
        with patch.object(m,"run",side_effect=[{"status":"signal"},{"status":"timeout"}]):
            node=m.check({"name":"example"},1)
            self.assertEqual(node.get("outcome"),"rust_review")
