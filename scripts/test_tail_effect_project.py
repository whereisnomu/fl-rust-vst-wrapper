"""Structural checks for the pinned disposable FL effect experiment."""
import hashlib
from pathlib import Path
import unittest

import menu_bridge as menu
import recover_native as recovery
import tail_effect_project as lab


class EffectProject(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = lab.ROOT
        source = root / "target/hybrid-output/effect.flp"
        favourite = root / "target/tail-index-verified/userdata/FL Studio/Presets/Plugin database/Installed/Effects/VST3/FL Wrapper Test Effect.fst"
        cls.target = root / "dist/FL Wrapper Test Effect.vst3"
        cls.wrapper = root / "dist/FL Rust Wrapper Effect.vst3"
        if not all(p.exists() for p in (source, favourite, cls.target, cls.wrapper)):
            raise unittest.SkipTest("Pinned local FL experiment inputs are unavailable")
        cls.source = source.read_bytes()
        cls.favourite = favourite.read_bytes()

    def test_only_selected_event_changes(self):
        event, end, outer = lab.fixture_event(self.source)
        for wrapped in (False, True):
            out = lab.make_project(self.source, self.favourite, self.target, self.wrapper, wrapped)
            self.assertEqual(out[22:event + 1], self.source[22:event + 1])
            self.assertEqual(out[-len(self.source[end:]):], self.source[end:])
            self.assertEqual(int.from_bytes(out[18:22], "little"), len(out) - 22)
            pos = event + 1
            size = shift = 0
            while True:
                byte = out[pos]
                pos += 1
                size |= (byte & 127) << shift
                shift += 7
                if byte < 128:
                    break
            result = recovery.fields(out[pos:pos + size], 13)
            self.assertEqual(result[52], menu.FX_CID if wrapped else lab.FIXTURE_CID)
            if wrapped:
                inner = recovery.fields(result[53], 1)
                blob = inner[3]
                path_length = int.from_bytes(blob[5:9], "little")
                state = blob[30 + path_length:]
                component = recovery.fields(outer[53], 1)[3]
                self.assertEqual(state, b"SSV3\x01" + menu.u32(len(component)) + component + menu.u32(0))

    def test_changed_source_is_rejected(self):
        self.assertEqual(hashlib.sha256(self.source).hexdigest(), lab.SOURCE_SHA256)
        with self.assertRaisesRegex(ValueError, "pinned"):
            lab.make_project(self.source + b"x", self.favourite, self.target, self.wrapper, False)

    def test_all_effects_replaced(self):
        out = lab.make_project(self.source, self.favourite, self.target, self.wrapper, True, all_effects=True)
        with self.assertRaisesRegex(ValueError, "found 0"):
            lab.fixture_events(out)
        self.assertEqual(int.from_bytes(out[18:22], "little"), len(out) - 22)
        self.assertEqual(out.count(menu.FX_CID) - self.source.count(menu.FX_CID), 2)

    def test_gain_override_changes_both_saved_states(self):
        import struct
        zero = lab.make_project(self.source, self.favourite, self.target, self.wrapper, True, True, 0.0)
        one = lab.make_project(self.source, self.favourite, self.target, self.wrapper, True, True, 1.0)
        prefix = b"SSV3\x01" + menu.u32(8)
        self.assertEqual(zero.count(prefix + struct.pack("<d", 0.0) + menu.u32(0)), 2)
        self.assertEqual(one.count(prefix + struct.pack("<d", 1.0) + menu.u32(0)), 2)
        split = lab.make_project(self.source, self.favourite, self.target, self.wrapper, True, True, (0.0, 1.0))
        zero_state = prefix + struct.pack("<d", 0.0) + menu.u32(0)
        one_state = prefix + struct.pack("<d", 1.0) + menu.u32(0)
        self.assertEqual(split.count(zero_state), 1)
        self.assertEqual(split.count(one_state), 1)
        self.assertLess(split.index(zero_state), split.index(one_state))

    def test_invalid_gain_controls_are_rejected(self):
        for wrapped, all_effects, gain in ((False, True, 0.0), (True, False, (0.0, 1.0)),
                                           (True, True, (0.0,)), (True, True, float("nan"))):
            with self.subTest(wrapped=wrapped, all_effects=all_effects, gain=gain):
                with self.assertRaises(ValueError):
                    lab.make_project(self.source, self.favourite, self.target, self.wrapper,
                                     wrapped, all_effects, gain)

    def test_replace_odin_with_fixture(self):
        root = lab.ROOT
        favourite = root / "target/tail-index-verified/userdata/FL Studio/Presets/Plugin database/Installed/Generators/VST3/FL Wrapper Test.fst"
        target = root / "target/tail-fl-lab/FL Wrapper Test.vst3"
        wrapper = root / "dist/FL Rust Wrapper.vst3"
        if not all(p.exists() for p in (favourite, target, wrapper)):
            self.skipTest("Fixture instrument lab inputs are unavailable")
        result = lab.replace_odin(self.source, favourite.read_bytes(), target, wrapper)
        self.assertNotIn(b"Odin III.vst3", result)
        self.assertEqual(int.from_bytes(result[18:22], "little"), len(result) - 22)
        self.assertIn(lab.INSTRUMENT_CID + str(target.resolve()).encode(), result)
        with self.assertRaisesRegex(ValueError, "found 0"):
            lab.replace_odin(result, favourite.read_bytes(), target, wrapper)

    def test_gain_state_changes_only_expected_plugin(self):
        import io
        import json
        import zipfile
        event, end, outer = next(x for x in lab.plugin_events(self.source) if x[2].get(52) == lab.GAIN_CID)
        result = lab.gain_state(self.source, "0")
        self.assertEqual(result[22:event + 1], self.source[22:event + 1])
        self.assertTrue(result.endswith(self.source[end:]))
        changed = next(x[2] for x in lab.plugin_events(result) if x[2].get(52) == lab.GAIN_CID)
        self.assertEqual({k: v for k, v in changed.items() if k != 53},
                         {k: v for k, v in outer.items() if k != 53})
        component = recovery.fields(changed[53], 1)[3]
        with zipfile.ZipFile(io.BytesIO(component[8:])) as archive:
            self.assertEqual(json.loads(archive.read("state.json"))["model"]["gain"], "0")
        with self.assertRaises(ValueError):
            lab.gain_state(result, "1")


if __name__ == "__main__":
    unittest.main()
