import unittest
from recover_native import fields, pack, recover, unwrap, u32, CID
from menu_bridge import FX_NAME, FX_CID, title_event, varint, NAME


def project(body):
    return b"FLhd"+u32(6)+bytes(6)+b"FLdt"+u32(len(body))+body


def event(data):
    return b"\xd5"+varint(len(data))+data


class Recovery(unittest.TestCase):
    def setUp(self):
        path = b"C:/Plugins/Kontakt 8.vst3"
        self.native = {50:u32(8)+bytes(12), 52:b"NTSVKik8ontakt 8",
                       54:b"Kontakt 8", 55:path, 56:b"Native Instruments"}
        self.fst = project(event(pack(8, self.native)))
        self.component = u32(16)+bytes(4)+u32(1)+b"hsin\0\0\0\0"
        state = b"SSV3\1"+u32(16)+self.component
        self.blob = (b"FLRW\2"+u32(len(path))+u32(len(state))+b"\1"
                     +self.native[52]+path+state)

    def test_roundtrip(self):
        for label in (NAME, "Kontakt 8", "Kontakt 8 (Rust)"):
            inner = pack(1, {1:bytes(64), 3:self.blob, 2:b"", 4:b"old IDs"})
            outer = {1:b"",2:b"",30:b"",32:b"",**self.native,53:inner}
            outer.update({52:CID,54:NAME.encode()})
            data = project(b"\xc7\x0c26.2.2"+bytes(6)+b"\xc9\x1e"
                           +"Fruity Wrapper\0".encode("utf-16le")+b"\xd4\x34"+bytes(52)
                           +title_event(label)+b"\x9b"+bytes(4)+b"\x80"+bytes(4)
                           +b"\x29\1"+event(pack(13,outer))+b"\0\1\xd1\x14"+bytes(20))
            result = recover(data, self.fst)
            self.assertIn(self.component, result)
            second = data[data.index(b"\xc9\x1e"):]
            pair = recover(project(data[22:]+second), self.fst)
            self.assertEqual(pair.count(self.component), 2)
            self.assertNotIn(CID, pair)
            self.assertNotIn(b"old IDs", result)
            self.assertEqual(result[18:22], u32(len(result)-22))
            with self.assertRaises(ValueError):
                recover(result, self.fst)

    def test_wrong_class_or_path(self):
        for bad in (self.blob.replace(self.native[52], CID), self.blob.replace(b"C:", b"D:")):
            with self.assertRaises(ValueError):
                unwrap(bad,self.native)

    def test_corrupt_state(self):
        for bad in (self.blob[:-1], self.blob.replace(b"hsin",b"XXXX")):
            with self.assertRaises(ValueError):
                unwrap(bad,self.native)
        with self.assertRaises(ValueError):
            fields(pack(1,{3:b"x"})[:-1],1)



    def test_instrument_and_mixer_slot(self):
        from recover_native import recover_all, SUPPORTED
        data = b"\xc7\x0c26.2.2"+bytes(6)
        favs = []
        components = [b"VC2!<Odin/>", u32(1)+u32(7)+b"PK\3\4abc"]
        for fx, name in enumerate((b"Odin III", b"kHs Gain")):
            cid, kind = SUPPORTED[name]
            path = b"C:/Plugins/"+name+b".vst3"
            native = {50:u32(kind)+bytes(12),52:cid,54:name,55:path,56:b"Test"}
            favs.append(project(event(pack(8,native))))
            component = components[fx]
            state = b"SSV3\1"+u32(len(component))+component+bytes(4)
            blob = b"FLRW\2"+u32(len(path))+u32(len(state))+b"\1"+cid+path+state
            inner = pack(1,{1:bytes(64),3:blob,2:b"",4:b"old IDs"})
            outer = {1:b"",2:b"",30:b""}
            if fx:
                outer[31] = b"input"
            outer.update({32:b"output",**native,53:inner})
            outer[52] = FX_CID if fx else CID
            outer[54] = (FX_NAME if fx else NAME).encode()
            data += (b"\xc9\x1e"+"Fruity Wrapper\0".encode("utf-16le")+b"\xd4\x34"+bytes(52)
                     +(b"" if fx else title_event("Odin III (Rust)"))
                     +b"\x9b"+bytes(4)+b"\x80"+bytes(4)+bytes([41,1-fx])
                     +event(pack(13,outer))+(b"b\2\0" if fx else b"\0\1\xd1\x14"+bytes(20)))
        for i, key in enumerate((CID, FX_CID)):
            other = (FX_CID, CID)[i]
            partial = recover_all(project(data), [favs[i]], missing=(key,))
            self.assertNotIn(key, partial)
            self.assertIn(other, partial)
            self.assertEqual(partial.count(b"FLRW"), 1)
            self.assertEqual(recover_all(partial, [favs[1-i]]), recover_all(project(data), favs))
        result = recover_all(project(data), favs)
        for part in components + [b"input", b"output"]:
            self.assertIn(part,result)
        self.assertTrue(result.endswith(b"b\2\0"))
        with self.assertRaises(ValueError):
            recover_all(project(data), favs[:1])
