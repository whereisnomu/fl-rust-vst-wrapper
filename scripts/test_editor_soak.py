import unittest

from editor_soak import summarize


def fixture(growth=0):
    return "".join(
        f"compact_cycle={index} hide_show_remove=ok\n"
        "worker_capture_released=ok\nremoved_capture_released=ok\n"
        "hidden_queue_responsive=ok\nworker_changed=1->2\n"
        f"host_ui={index} windows=2 modules=imm32\n"
        f"sample={index} pid=0 gdi={9 + index * growth} user=7 handles=113 private=2359296\n"
        for index in range(12)
    )


class SoakTests(unittest.TestCase):
    def test_ui_transition_preserves_warmup_samples(self):
        log = fixture().replace("host_ui=1 windows=2 modules=imm32",
                                "host_ui=1 windows=3 modules=msctf,imm32")
        case = summarize(log, 12, "fixture")
        self.assertEqual(case.get("status"), "pass")
        self.assertEqual(case[0].get("ui_changes"), "0:2:imm32|1:3:msctf,imm32|2:2:imm32")
        self.assertEqual(len(case[0].find("handles").get("samples").split(",")), 12)

    def test_growth(self):
        self.assertEqual(summarize(fixture(), 12, "fixture").get("status"), "pass")
        result = summarize(fixture(1), 12, "fixture")
        self.assertEqual(result.get("status"), "growth")
        self.assertEqual(result[0].find("gdi").get("samples"), ",".join(map(str, range(9, 21))))
        self.assertIsNone(result[0].find("user").get("samples"))

    def test_late_jump_still_fails_with_history(self):
        log = fixture().splitlines()
        for i in range(len(log)):
            if log[i].startswith(("sample=8 ", "sample=9 ", "sample=10 ", "sample=11 ")):
                log[i] = log[i].replace("handles=113", "handles=160")
        result = summarize("\n".join(log), 12, "fixture")
        self.assertEqual(result.get("status"), "growth")
        self.assertEqual(result[0].find("handles").get("samples").split(","),
                         ["113"] * 8 + ["160"] * 4)

    def test_missing_queue_and_wrong_order(self):
        for key in ("hidden_queue_responsive=ok", "removed_capture_released=ok",
                    "compact_cycle=5", "sample=7", "worker_changed=", "host_ui=4"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                summarize(fixture().replace(key, "", 1), 12, "fixture")

    def test_native_must_have_one_stable_worker(self):
        log = fixture() + "visible_child=240x240\n" * 24
        log += ("idle_stage=hide capture=free responsive_windows=2\n"
                "idle_stage=remove capture=free responsive_windows=1\n") * 12
        with self.assertRaises(ValueError):
            summarize(log, 12, "native")
        log += "".join(line.replace("pid=0", "pid=387") + "\n"
                       for line in log.splitlines() if line.startswith("sample="))
        result = summarize(log, 12, "native")
        self.assertEqual([p.get("role") for p in result], ["host", "worker"])
        self.assertNotIn("387", str(result[1].attrib))
        self.assertEqual(result.get("idle_responses"), "36")
        self.assertEqual(result[0].get("ui_changes"), "0:2:imm32")
        with self.assertRaises(ValueError):
            summarize(log.replace("windows=1", "windows=0", 1), 12, "native")
        with self.assertRaises(ValueError):
            summarize(log.replace("pid=387", "pid=105", 1), 12, "native")
        with self.assertRaises(ValueError):
            summarize(log.replace("visible_child=", "", 1), 12, "native")
