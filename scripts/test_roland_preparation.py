import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('roland_preparation', Path(__file__).with_name('roland-preparation-r03.py'))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class MidiTraceTests(unittest.TestCase):
    def setUp(self):
        self.on = 'position=4700 offset=25 status=144 note=36 velocity=100 present=true playing=true'
        self.off = 'position=9400 offset=50 status=128 note=36 velocity=64 present=true playing=true'

    def test_accepts_absolute_positions_across_blocks(self):
        self.assertEqual(len(module.validated_midi([self.on, self.off])), 2)

    def test_rejects_missing_or_extra_events(self):
        for lines in ([self.on], [self.on, self.off, self.off]):
            with self.subTest(lines=lines), self.assertRaises(ValueError):
                module.validated_midi(lines)

    def test_rejects_wrong_event_or_context(self):
        for bad in (self.off.replace('offset=50', 'offset=51'),
                    self.off.replace('status=128', 'status=144'),
                    self.off.replace('playing=true', 'playing=false'),
                    self.off.replace('offset=50', 'offset=-1')):
            with self.subTest(event=bad), self.assertRaises(ValueError):
                module.validated_midi([self.on, bad])

    def test_vst3_events_are_checked(self):
        on = 'position=4725 offset=0 type=0 bus=0 channel=0 pitch=36 velocity=0.787401557'
        off = 'position=9450 offset=0 type=1 bus=0 channel=0 pitch=36 velocity=0.503937006'
        self.assertEqual(len(module.validated_vst3_midi([on, off])), 2)
        for bad in (off.replace('channel=0', 'channel=1'), off.replace('velocity=0.503937006', 'velocity=0')):
            with self.subTest(event=bad), self.assertRaises(ValueError):
                module.validated_vst3_midi([on, bad])


if __name__ == '__main__':
    unittest.main()
