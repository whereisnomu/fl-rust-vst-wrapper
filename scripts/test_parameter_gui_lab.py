import importlib.util
from pathlib import Path
import subprocess
import unittest
import tempfile
from unittest.mock import Mock


spec = importlib.util.spec_from_file_location("parameter_gui_lab", Path(__file__).with_name("parameter-gui-lab.py"))
lab = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lab)


class ParameterGuiLabTests(unittest.TestCase):
    def test_stop_file_rejects_unsafe_and_existing_names(self):
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)
            self.assertEqual(lab.stop_file(out, "stop-02.txt"), out / "stop-02.txt")
            for name in ("../stop.txt", "stop-1.txt", "CON", "stop-02.txt."):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    lab.stop_file(out, name)
            (out / "stop-02.txt").touch()
            with self.assertRaises(FileExistsError):
                lab.stop_file(out, "stop-02.txt")

    def test_run_name_is_a_safe_single_component(self):
        self.assertEqual(lab.output_dir("parameter-gui-03").name, "parameter-gui-03")
        for name in ("../other", "parameter-gui-03/other", "parameter-gui-03.", "CON", "parameter-gui-1"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                lab.output_dir(name)

    def test_stop_escalates_only_after_timeout(self):
        proc = Mock()
        proc.poll.return_value = None
        proc.wait.side_effect = [subprocess.TimeoutExpired("FL", 15), 0]
        lab.stop_process(proc)
        proc.terminate.assert_called_once()
        proc.kill.assert_called_once()
        self.assertEqual(proc.wait.call_count, 2)

    def test_already_exited_process_is_left_alone(self):
        proc = Mock()
        proc.poll.return_value = 0
        lab.stop_process(proc)
        proc.terminate.assert_not_called()
        proc.kill.assert_not_called()


if __name__ == "__main__":
    unittest.main()
