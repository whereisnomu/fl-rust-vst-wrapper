import tempfile
import unittest
from pathlib import Path
from menu_bridge import apply, bridge, chunk, plan, u32, varint, parse, CID


class FavouriteTests(unittest.TestCase):
    def test_release_audit_missing_backup(self):
        from release_check import verify_menu
        folder = self.root / "Generators"
        folder.mkdir()
        path = folder / self.path.name
        path.write_bytes(self.original.replace(chunk(50,bytes(16)),chunk(50,u32(8)+bytes(12))))
        apply([plan(folder,self.backup,path.stem)])
        active = path.read_bytes()
        self.assertEqual(verify_menu(self.root, self.backup), 1)
        self.assertEqual(verify_menu(self.root, self.backup, rehearse=True), 1)
        self.assertEqual(path.read_bytes(), active)
        (self.backup / path.name).unlink()
        with self.assertRaisesRegex(ValueError, "recovery"):
            verify_menu(self.root, self.backup)
        self.assertEqual(path.read_bytes(), active)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.backup = self.root/"menu-originals"
        self.path = self.root/"Instrument"/"Odin III.fst"
        self.path.parent.mkdir()
        target = self.root/"FL Wrapper Test.vst3"
        target.touch()
        body = u32(8)+b"".join(chunk(k, v) for k,v in (
            (2,bytes(25)),(50,bytes(16)),(52,bytes(16)),(54,b"Test"),(55,str(target).encode())))
        event = b"\xd5"+varint(len(body))+body
        self.original = b"FLhd"+bytes(10)+b"FLdt"+u32(len(event))+event
        self.path.write_bytes(self.original)

    def test_vst2_index_restore_without_index(self):
        from menu_bridge import plan_path
        root = self.root/"Generators"
        root.mkdir()
        path = root/"Purity_x64.fst"
        index = self.root/"Installed"/"Generators"/"VST"/path.name
        index.parent.mkdir(parents=True)
        target = self.root/"Purity.dll"
        target.touch()
        def record(extra):
            body = u32(8)+b"".join(chunk(k,v) for k,v in [
                (2,bytes(25)),(50,u32(4)+bytes(12)),(51,b"RCXL"),(54,b"Purity"),*extra])
            event = b"\xd5"+varint(len(body))+body
            return b"FLhd"+bytes(10)+b"FLdt"+u32(len(event))+event
        path.write_bytes(record([]))
        index.write_bytes(record([(55,str(target).encode())]))
        apply([plan_path(root,self.backup,path)])
        self.assertIn(str(target).encode(),path.read_bytes())
        index.unlink()
        apply([plan_path(root,self.backup,path,True)])
        self.assertEqual(path.read_bytes(),record([]))

    def update(self, restore=False):
        apply([plan(self.path.parent,self.backup,"Odin III",restore)])

    def test_roundtrip(self):
        self.update()
        self.update()
        fields = parse(self.path.read_bytes())[1]
        self.assertEqual(fields[52], CID)
        self.assertIn(b"FLRW", fields[53])
        self.assertIn(b"FL Wrapper Test.vst3", fields[53])
        self.update(True)
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_reject_modified(self):
        self.update()
        self.path.write_bytes(b"edited")
        with self.assertRaises(ValueError):
            self.update(True)
        self.assertEqual(self.path.read_bytes(), b"edited")

    def test_reject_invalid(self):
        for data in (self.original[:-1], bridge(self.original), b""):
            with self.assertRaises(ValueError):
                bridge(data)

    def test_stale_temp_file_is_preserved_and_does_not_block_updates(self):
        temp = self.path.with_name("menu.tmp")
        temp.write_bytes(b"busy")
        self.update()
        self.assertEqual(temp.read_bytes(), b"busy")
        self.assertEqual(parse(self.path.read_bytes())[1][52], CID)

    def test_effect_missing_module_recovery(self):
        from menu_bridge import FX_CID, recovery
        folder = self.root/"Effects"
        folder.mkdir()
        path = folder/"kHs Gain.fst"
        original = self.original.replace(chunk(50,bytes(16)),chunk(50,u32(7)+bytes(12)))
        path.write_bytes(original)
        apply([plan(folder,self.backup/"Effects",path.stem)])
        self.assertEqual(parse(path.read_bytes())[1][52],FX_CID)
        apply(recovery(self.root,self.backup,modules=(self.root,self.root)))
        self.assertEqual(path.read_bytes(),original)

    def test_bulk_roundtrip(self):
        from menu_bridge import bulk, recovery
        db = self.root/"db"
        binary=self.root/"FL Wrapper Test.vst3"
        binary.write_bytes(b"MZ"+bytes(58)+u32(64)+bytes.fromhex("504500006486"))
        paths = []
        for kind,num in (("Effects",7),("Generators",8)):
            path=db/kind/self.path.name
            path.parent.mkdir(parents=True)
            data=self.original.replace(chunk(50,bytes(16)),chunk(50,u32(num)+bytes(12)))
            data=data.replace(chunk(52,bytes(16)),chunk(52,bytes(range(16))))
            path.write_bytes(data)
            paths.append((path,data))
        plans, skipped=bulk(db,self.backup)
        self.assertEqual(len(plans),2)
        self.assertFalse(skipped)
        apply(plans)
        self.assertTrue(all(x[3]==x[4] for x in bulk(db,self.backup)[0]))
        apply(recovery(db,self.backup,native=True))
        for path,data in paths:
            self.assertEqual(path.read_bytes(),data)

    def test_restore_skips_edited_favourite_and_recovers_others(self):
        from menu_bridge import recovery
        folder = self.root/"Effects"
        folder.mkdir()
        original = self.original.replace(chunk(50,bytes(16)),chunk(50,u32(7)+bytes(12)))
        paths = [folder/"kHs Gain.fst", folder/"SNESVerb.fst"]
        for path in paths:
            path.write_bytes(original)
            apply([plan(folder, self.backup/"Effects", path.stem)])
        paths[0].write_bytes(b"my edited preset")
        conflicts = []
        apply(recovery(self.root, self.backup, native=True, conflicts=conflicts))
        self.assertEqual(conflicts, [paths[0]])
        self.assertEqual(paths[0].read_bytes(), b"my edited preset")
        self.assertEqual(paths[1].read_bytes(), original)

    def test_upgrade_restores_only_known_generated_editor_favourites(self):
        from menu_bridge import auto_plans, bulk
        from unittest.mock import patch
        quarantine = patch("menu_bridge.NATIVE_EDITOR_IDS",
                           frozenset([bytes.fromhex("88994f4ba536774dbb76b380ca2aa909")]))
        quarantine.start()
        self.addCleanup(quarantine.stop)
        db = self.root/"db"
        folder = db/"Generators"
        folder.mkdir(parents=True)
        path = folder/self.path.name
        original = self.original.replace(chunk(50,bytes(16)),chunk(50,u32(8)+bytes(12)))
        original = original.replace(chunk(52,bytes(16)),chunk(52,bytes.fromhex("88994f4ba536774dbb76b380ca2aa909")))
        path.write_bytes(original)
        with patch("menu_bridge.intact",return_value=True):
            self.assertFalse(auto_plans(db,self.backup))
        apply([plan(folder,self.backup,path.stem)])
        generated = path.read_bytes()
        self.assertNotEqual(original, generated)
        path.write_bytes(generated+b"external")
        self.assertFalse(bulk(db,self.backup)[0])
        path.write_bytes(generated)
        (self.root/"FL Wrapper Test.vst3").unlink()
        plans, skipped = bulk(db,self.backup)
        self.assertIn(path, skipped)
        apply(plans)
        self.assertEqual(path.read_bytes(), original)
        self.assertFalse(bulk(db,self.backup)[0])

    def test_auto_respects_restore_and_missing_module(self):
        from menu_bridge import auto_plans
        from unittest.mock import patch
        db=self.root/"db"
        folder=db/"Effects"
        folder.mkdir(parents=True)
        target=self.root/"SNESVerb.dll"
        target.write_bytes(b"MZ"+bytes(58)+u32(64)+bytes.fromhex("504500006486"))
        body=u32(8)+b"".join(chunk(k,v) for k,v in (
            (2,bytes(25)),(50,bytes(16)),(51,b"bvnS"),(54,b"SNESVerb"),(55,str(target).encode())))
        event=b"\xd5"+varint(len(body))+body
        original=b"FLhd"+bytes(10)+b"FLdt"+u32(len(event))+event
        path=folder/"SNESVerb.fst"
        path.write_bytes(original)
        with patch("menu_bridge.intact",return_value=True):
            apply(auto_plans(db,self.backup))
            fields=parse(path.read_bytes())[1]
            self.assertEqual(fields[50],u32(7)+bytes(12))
            self.assertNotIn(51,fields)
            self.assertIn(str(target).encode(),fields[53])
            self.assertFalse(auto_plans(db,self.backup))
        with patch("menu_bridge.intact",return_value=False):
            apply(auto_plans(db,self.backup))
            self.assertEqual(path.read_bytes(),original)
        with patch("menu_bridge.intact",return_value=True):
            self.assertFalse(auto_plans(db,self.backup))
