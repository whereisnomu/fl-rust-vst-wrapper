from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import launch_project as lp


class Launch(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.source = Path(temp.name)/"Demo.flp"
        self.source.write_bytes(lp.CID)
        self.enterContext(patch.object(lp, "intact", return_value=False))

    def test_native_passes_through(self):
        self.source.write_bytes(b"native")
        self.assertEqual(lp.prepare(self.source, self.fail), self.source)

    def test_missing_effect_stops(self):
        self.source.write_bytes(lp.FX_CID)
        with self.assertRaises(ValueError):
            lp.prepare(self.source, self.fail)

    def test_cancel_and_collision(self):
        backup = self.source.parent/"FLWrapperTest/menu-originals/Instrument/Kontakt 8.fst"
        backup.parent.mkdir(parents=True)
        backup.write_bytes(b"test")
        with patch.dict(lp.os.environ,LOCALAPPDATA=str(self.source.parent)), \
                patch.object(lp, "parse", return_value=(None,{55:str(self.source).encode()})), \
                patch.object(lp, "recover_all", return_value=b"converted"):
            self.assertIsNone(lp.prepare(self.source, lambda _: False))
            first = self.source.with_name("Demo (Native).flp")
            self.assertFalse(first.exists())
            first.write_bytes(b"existing")
            second = lp.prepare(self.source, lambda _: True)
            self.assertEqual(second.name, "Demo (Native 2).flp")
            self.assertEqual(second.read_bytes(), b"converted")
            self.assertEqual(first.read_bytes(), b"existing")
            self.assertEqual(self.source.read_bytes(), lp.CID)

    def test_only_missing_module_is_recovered(self):
        self.source.write_bytes(lp.CID + lp.FX_CID)
        for missing in (lp.CID, lp.FX_CID):
            with patch.object(lp, "intact", side_effect=[missing != lp.CID, missing != lp.FX_CID]), patch.object(lp, "recover_all", return_value=b"converted") as convert:
                self.assertIsNone(lp.prepare(self.source, lambda _: False))
                self.assertEqual(convert.call_args.kwargs["missing"], (missing,))

    def test_reinstall_only_referenced_module(self):
        self.source.write_bytes(lp.FX_CID)
        with patch.object(lp,"intact",side_effect=[False,False,True]):
            calls = []
            result = lp.prepare(self.source,self.fail,lambda modules: calls.extend(modules) or True)
        self.assertEqual(calls,[lp.FX_MODULE])
        self.assertEqual(result,self.source.resolve())
        self.assertEqual(self.source.read_bytes(),lp.FX_CID)
