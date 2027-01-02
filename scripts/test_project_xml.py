"""Tests for XML record validation."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import xml.etree.ElementTree as ET

from validate_project_xml import RECORDS, validate, validate_audio, validate_queues, validate_recovery, verify_samples


class ValidationTests(unittest.TestCase):
    def test_signal_requires_stall_accounting_stereo_counts_and_matching_build(self):
        from validate_project_xml import validate_signal
        path = Path(__file__).resolve().parents[1] / "evidence"
        audio = ET.parse(path / "signal-r02-audio.xml").getroot()
        for field in ("delay", "fixed_l", "fixed_r", "over_r", "silent_frames", "affected_callbacks", "rust_allocations"):
            signal = ET.parse(path / "signal-r02.xml").getroot()
            signal[1].set(field, "0" if field != "rust_allocations" else "1")
            with self.assertRaises(ValueError):
                validate_signal(signal, audio)
        signal = ET.parse(path / "signal-r02.xml").getroot()
        validate_signal(signal, audio)
        signal.set("probe_sha256", "a" * 64)
        with self.assertRaises(ValueError):
            validate_signal(signal, audio)

    def test_export_requires_matching_footer_and_correct_slot(self):
        from validate_project_xml import validate_exports
        path = Path(__file__).resolve().parents[1] / "evidence"
        for index, key, value in ((0, "peak", "1"), (1, "peak", "nan"),
                                  (5, "footer", "(Rust)"), (5, "failed_blocks", "0")):
            reports = [ET.parse(path / f"export-r01{suffix}.xml").getroot()
                       for suffix in ("", "-host", "-audio")]
            reports[1][index].set(key, value)
            with self.assertRaises(ValueError):
                validate_exports(*reports)
        reports[1][5].set("failed_blocks", "12")
        validate_exports(*reports)
        reports[0][0].set("plugin", "another.vst3")
        with self.assertRaises(ValueError):
            validate_exports(*reports)

    @staticmethod
    def example_plan():
        goal = ET.fromstring('<goal><milestone status="active"><next_action ref="R01"/></milestone></goal>')
        plan = ET.fromstring('<roadmap status="active" next="R01"><phase id="A"/></roadmap>')
        for key, deps in (("R01", ""), ("R02", "R01")):
            row = ET.SubElement(plan[0], "task", id=key, status="planned", depends=deps)
            for name in ("title", "scope", "action", "accept"):
                ET.SubElement(row, name).text = name
        return plan, goal

    def test_roadmap_requires_ready_work_and_local_evidence(self):
        from validate_project_xml import validate_roadmap
        for field, value in (("id", "R02"), ("depends", "R01"), ("depends", "R99"),
                             ("status", "done"), ("status", "unverified")):
            with self.subTest(field=field, value=value):
                plan, goal = self.example_plan()
                plan.set("next", "R02")
                goal.find("milestone/next_action").set("ref", "R02")
                plan[0][0].set("status", "done")
                if field != "status" or value != "done":
                    ET.SubElement(ET.SubElement(plan[0][0], "evidence"), "link", href="sample.xml").text = "Test"
                    validate_roadmap(plan, goal)
                plan.find("phase/task").set(field, value)
                with self.assertRaises(ValueError):
                    validate_roadmap(plan, goal)

    def test_roadmap_rejects_skipped_dependencies_and_goal_drift(self):
        from validate_project_xml import validate_roadmap
        plan, goal = self.example_plan()
        plan.set("next", "R02")
        goal.find("milestone/next_action").set("ref", "R02")
        with self.assertRaises(ValueError):
            validate_roadmap(plan, goal)
        plan.set("next", "R01")
        with self.assertRaises(ValueError):
            validate_roadmap(plan, goal)

    def test_timeout_requires_one_host_and_the_same_failure(self):
        from kontakt_pair import wait_us
        from unittest.mock import Mock
        trace = Mock()
        events = ("unix_us=100 pid=7 trace=1 load_failed worker response to request 4 timed out\n"
                  "unix_us=125 pid=7 trace=2 offline_failed status=Load failed: worker response to request 4 timed out\n")
        trace.read_text.return_value = events
        self.assertEqual(wait_us(trace), 25)
        for bad in (events.replace("pid=7 trace=2", "pid=8 trace=2"),
                    events.replace("failed: worker", "failed: another")):
            trace.read_text.return_value = bad
            with self.assertRaises(ValueError):
                wait_us(trace)

    def test_kontakt_failure_cannot_be_counted_as_a_successful_export(self):
        from kontakt_pair import validate_kontakt
        path = Path(__file__).resolve().parents[1] / "evidence/kontakt-after.xml"
        for index, key, value in ((0, "peak", "1"), (1, "first_frame", "-1"),
                                  (3, "pcm_sha256", "0" * 64), (4, "loaded", "False"),
                                  (5, "extra_wait_us", "9500000"), (5, "loaded", "True"),
                                  (5, "sync_after_exit", "False"), (0, "first_frame", None),
                                  (1, "peak", None)):
            with self.subTest(index=index, key=key):
                report = ET.parse(path).getroot()
                if value is None:
                    del report[index].attrib[key]
                else:
                    report[index].set(key, value)
                with self.assertRaises(ValueError):
                    validate_kontakt(report, report.get("setup_sha256"))

    def test_phase_requires_empty_control_and_restored_sound_in_both_formats(self):
        from phase_pair import validate_phase
        path = Path(__file__).resolve().parents[1] / "evidence/phase-sessions.xml"
        for index, key, value in ((0, "peak", "70"), (1, "format", "VST2"),
                                  (2, "first_frame", "-1"), (3, "loaded", "False"),
                                  (3, "window_peaks", "100,100,100,100,0,100,100,100")):
            with self.subTest(index=index, key=key):
                report = ET.parse(path).getroot()
                report[index].set(key, value)
                with self.assertRaises(ValueError):
                    validate_phase(report, report.get("setup_sha256"))

    def test_incomplete_recovery_is_rejected(self):
        evidence = Path(__file__).resolve().parents[1] / "evidence"
        for case, key, value in ((0, "idle_responses", "0,1"), (2, "workers", "1"),
                                 (3, "native_attempts", "2"), (4, "gains", "0.25"),
                                 (5, "stereo_frames_per_gain", "0")):
            fixture = ET.parse(evidence / "vendor-fixture.xml").getroot()
            fixture[case].set(key, value)
            with self.assertRaises(ValueError):
                validate_recovery(fixture, ET.parse(evidence / "audiority-views.xml").getroot())

    def test_idle_coverage_and_resource_excursions(self):
        evidence = Path(__file__).resolve().parents[1] / "evidence"
        report = ET.parse(evidence / "input-queues.xml").getroot()
        reference = ET.parse(evidence / "multi-public.xml").getroot()
        for value in ("1,1,1", "1,0,1,1", "1,1,1,1,1"):
            report[0].set("idle_responses", value)
            with self.assertRaises(ValueError):
                validate_queues(report, reference)
        run = ET.parse(evidence / "input-history.xml").getroot()[2]
        run[-1].set("status", "pass")
        with self.assertRaises(ValueError):
            verify_samples(run)

    def test_incomplete_renders_are_rejected(self):
        source = Path(__file__).resolve().parents[1] / "evidence/audio-regression.xml"
        for field, value in (("live", "4"), ("rate", "48000"), ("exact_samples", "0"),
                             ("ready_ms", "-1")):
            with self.subTest(field=field):
                report = ET.parse(source).getroot()
                report[0][1].set(field, value)
                with self.assertRaises(ValueError):
                    validate_audio(report)
        report = ET.parse(source).getroot()
        del report[-1]
        with self.assertRaises(ValueError):
            validate_audio(report)

    def test_project_records(self):
        self.assertEqual(validate(Path(__file__).resolve().parents[1]), [])

    def test_invalid_records_and_links(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            for name, tag in RECORDS.items():
                (root / name).write_text(
                    f'<{tag} version="1"><title>Test</title>'
                    f'<link href="missing.xml">Missing</link></{tag}>', encoding="utf-8"
                )
            errors = validate(root)
            self.assertEqual(sum("missing link target" in error for error in errors), len(RECORDS))
            self.assertEqual(sum(error.startswith("GUI regression:") for error in errors), 1)
            (root / "GOAL.xml").write_text("<goal>", encoding="utf-8")
            errors = validate(root)
            self.assertEqual(sum("missing link target" in error for error in errors), len(RECORDS) - 1)
            self.assertTrue(any(error.startswith("GOAL.xml:") for error in errors))


if __name__ == "__main__":
    unittest.main()
