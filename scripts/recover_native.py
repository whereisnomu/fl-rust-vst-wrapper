"""Experimental FL 26.2 VST3 recovery. Only trusted, unautomated projects."""
import argparse
from pathlib import Path
import struct
from menu_bridge import NAME, FX_NAME, CID, FX_CID, chunk, parse, title_event, u32, varint


def require(ok, message):
    if not ok:
        raise ValueError(message)


def fields(blob, version):
    require(blob[:4] == u32(version), "unexpected chunk version")
    pos = 4
    result = {}
    while pos < len(blob):
        require(pos + 12 <= len(blob), "short chunk")
        key, size = struct.unpack_from("<IQ", blob, pos)
        pos += 12
        require(key not in result and pos + size <= len(blob), "invalid chunk")
        result[key] = blob[pos:pos+size]
        pos += size
    return result


def pack(version, items):
    return u32(version) + b"".join(chunk(k, v) for k, v in items.items())


SUPPORTED = {
    b"Kontakt 8": (b"NTSVKik8ontakt 8", 8),
    b"Odin III": (bytes.fromhex("01efcdab8291ebfa536c6d744f646e33"), 8),
    b"kHs Gain": (bytes.fromhex("5116aba77200cc4400e35a8d00748379"), 7),
}


def bundle(path):
    if path.parent.name == "x86_64-win" and path.parent.parent.name == "Contents":
        return path.parents[2]
    return path


def unwrap(blob, native):
    require(blob[:5] == b"FLRW\x02" and len(blob) >= 30, "unknown preset")
    path_len, state_len = struct.unpack_from("<II", blob, 5)
    require(30 + path_len + state_len == len(blob) and state_len > 21, "bad preset size")
    require(blob[13:30] in (bytes(17), b"\1"+native[52]), "class mismatch")
    path = Path(blob[30:30+path_len].decode())
    require(bundle(path) == bundle(Path(native[55].decode())) and path.is_absolute(), "different plugin")
    state = blob[30+path_len:]
    require(state[:9] == b"SSV3\1"+u32(len(state)-13), "unsupported state")
    require(state[-4:] == bytes(4), "controller state unsupported")
    if native[52] == b"NTSVKik8ontakt 8":
        require(state[9:21] == u32(len(state)-13)+bytes(4)+u32(1)
                and state[21:25] == b"hsin", "unexpected Kontakt payload")
        return state[9:]
    component = state[9:-4]
    if native[54] == b"Odin III":
        require(component.startswith(b"VC2!") and b"<Odin" in component[:128],
                "unexpected Odin state")
    elif native[54] == b"kHs Gain":
        require(component.startswith(u32(1)+u32(len(component)-8)+b"PK\x03\x04"),
                "unexpected Gain state")
    return component


def recover(data, favourite):
    return recover_all(data, [favourite])


def recover_all(data, favourites, *, missing=(CID, FX_CID)):
    require(bool(missing) and set(missing) <= {CID, FX_CID}, "invalid missing modules")
    require(data[:10] == b"FLhd\x06\0\0\0\0\0" and data[14:22] == b"FLdt"+u32(len(data)-22)
            and data[22:30] == b"\xc7\x0c26.2.2", "expected FL 26.2.2 project")
    catalog = {}
    for favourite in favourites:
        _, native = parse(favourite)
        require({50,52,54,55,56} <= native.keys(), "missing VST3 metadata")
        spec = SUPPORTED.get(native[54])
        require(spec and native[52] == spec[0] and native[50] == u32(spec[1])+bytes(12),
                "unsupported native favourite")
        key = bundle(Path(native[55].decode()))
        require(key not in catalog, "duplicate native path")
        catalog[key] = native
    count = data.count(CID) + data.count(FX_CID)
    require(1 <= count <= 128 and count == data.count(b"FLRW"), "unsupported Rust project")
    # Resolve all offsets in the original before writing anything.
    parts = []
    offset = 22
    selected = sum(data.count(k) for k in set(missing))
    require(selected > 0, "missing module not referenced")
    for _ in range(selected):
        cid = min(data.index(k, offset) for k in set(missing) if data.find(k, offset) >= 0)
        start, end, replacement = channel(data, catalog, cid)
        require(offset <= start < cid < end, "overlapping channels")
        parts.extend((data[offset:start], replacement))
        offset = end
    body = b"".join(parts) + data[offset:]
    require(all(body.count(k) == (0 if k in missing else data.count(k)) for k in (CID, FX_CID))
            and body.count(b"FLRW") == count - selected, "unresolved bridge")
    return data[:18] + u32(len(body)) + body


def channel(data, catalog, cid):
    marker = b"\xc9\x1e" + "Fruity Wrapper\0".encode("utf-16le") + b"\xd4\x34"
    start = data.rfind(marker, 22, cid)
    require(start >= 0, "missing Fruity Wrapper")
    title = start + len(marker) + 52
    fx = data.startswith(FX_CID, cid)
    tail = title
    if data[title] == 203:
        require(data[title+1] < 128, "long channel name")
        tail += 2 + data[title+1]
    event = tail + 12
    require(data[tail:tail+1] == b"\x9b" and data[tail+5:tail+6] == b"\x80"
            and data[event-2:event+1] == bytes([41, int(not fx), 213]), "unexpected layout")
    pos = event + 1
    length = 0
    for shift in range(0, 35, 7):
        require(pos < len(data), "truncated event")
        byte = data[pos]
        pos += 1
        length |= (byte & 127) << shift
        if byte < 128:
            break
    end = pos + length
    boundary = b"\x62" if fx else b"\0\1\xd1\x14"
    require(data[event+1:pos] == varint(length) and data.startswith(boundary,end),
            "unexpected event boundary")
    outer = fields(data[pos:end], 13)
    expected = [1,2,30] + ([31] if fx else []) + [32,50,52,54,55,56,53]
    wrapper = FX_NAME if fx else NAME
    require(list(outer) == expected and outer[52] == (FX_CID if fx else CID)
            and outer[54] == wrapper.encode(), "unsupported wrapper")
    inner = fields(outer[53], 1)
    require(list(inner) == [1,3,2,4] and not inner[2], "unsupported controller state")
    blob = inner[3]
    require(len(blob) >= 30, "short preset")
    size = int.from_bytes(blob[5:9], "little")
    native = catalog.get(bundle(Path(blob[30:30+size].decode())))
    require(native and native[50] == outer[50] and native[50][0] == (7 if fx else 8),
            "missing matching original favourite")
    label = native[54].decode()
    require(title == tail or data[title:tail] in
            [title_event(n) for n in (wrapper, label, label+" (Rust)")], "custom name")
    inner[3] = unwrap(inner[3], native)
    del inner[4]  # Rust parameter IDs must not be applied to the native plugin.
    outer[53] = pack(1, inner)
    for k in (52,54,55,56):
        outer[k] = native[k]
    body = pack(13, outer)
    return title, end, ((title_event(label) if tail != title else b"") + data[tail:event+1]
                        + varint(len(body)) + body)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("source", "favourite", "destination"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--no-automation", action="store_true", required=True,
                        help="confirm no plugin automation or parameter links")
    parser.add_argument("--also", type=Path, action="append", default=[])
    args = parser.parse_args()
    require(args.destination.suffix.lower() == ".flp", "expected .flp destination")
    result = recover_all(args.source.read_bytes(), [p.read_bytes() for p in [args.favourite, *args.also]])
    with args.destination.open("xb") as file:
        file.write(result)

