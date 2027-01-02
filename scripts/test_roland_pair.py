import unittest
from pathlib import Path
import xml.etree.ElementTree as ET

from roland_pair import attack, last_signal, score, shift, validate, validate_trials


class RolandTests(unittest.TestCase):
    def test_tail_excludes_trailing_noise_in_both_channels(self):
        self.assertEqual(last_signal([512, -512]), -1)
        self.assertEqual(last_signal([600, 0, 0, -513, 400, 0]), 1)

    def test_trial_workers_use_the_same_projects_and_cannot_swap_outcomes(self):
        evidence = Path(__file__).resolve().parents[1] / "evidence"
        baseline = ET.parse(evidence / "roland-before.xml").getroot()
        ids = validate(baseline, baseline.get("setup_sha256"), before=True)
        path = evidence / "roland-trials.xml"
        validate_trials(ET.parse(path).getroot(), ids)
        for key, value in (("project_sha256", "0" * 64), ("attack_frame", "4410"),
                           ("note_peak", "900"), ("case", "repeat")):
            broken = ET.parse(path).getroot()
            broken[1][0].set(key, value)
            with self.assertRaises(ValueError):
                validate_trials(broken, ids)
        repeated = ET.parse(path).getroot()
        repeated[1].set("worker_sha256", repeated[0].get("worker_sha256"))
        with self.assertRaises(ValueError):
            validate_trials(repeated, ids)

    def test_attack_excludes_background_and_second_note(self):
        track = [50, -512] * 18900
        track[18900] = 9000
        self.assertEqual(attack(track, 0), {"note_peak": "512", "attack_frame": "-1"})
        track[2*4725 + 9] = -801
        self.assertEqual(attack(track, 4725), {"note_peak": "9000", "attack_frame": "4"})
        with self.assertRaises(ValueError):
            attack(track[:9450], 0)

    def test_offsets_only_change_eight_timestamps(self):
        original = score()
        self.assertEqual(shift(original, 0), original)
        shifted = shift(original, 24)
        self.assertEqual(len(shifted), len(original))
        for i in range(len(original) - 192, len(original), 24):
            self.assertEqual(int.from_bytes(shifted[i:i+4], "little"),
                             int.from_bytes(original[i:i+4], "little") + 24)
            self.assertEqual(shifted[i+4:i+24], original[i+4:i+24])

    def test_quiet_note_is_not_a_pass_even_if_first_frame_is_early(self):
        path = Path(__file__).resolve().parents[1] / "evidence/roland-before.xml"
        report = ET.parse(path).getroot()
        digest = report.get("setup_sha256")
        validate(report, digest, before=True)
        with self.assertRaises(ValueError):
            validate(report, digest)
        for key, value in (("last_above_512", "4000"), ("loaded", "False"), ("attack_frame", "20"),
                           ("project_sha256", "0" * 64), ("remaining", "1")):
            broken = ET.parse(path).getroot()
            broken[1][0].set(key, value)
            with self.assertRaises(ValueError):
                validate(broken, digest, before=True)
