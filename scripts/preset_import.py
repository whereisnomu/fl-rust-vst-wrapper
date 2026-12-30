"""Create separate Rust FSTs for known standalone FL Kontakt 8 v10 presets."""
from pathlib import Path
import argparse
from menu_bridge import parse, bridge, varint, u32
from recover_native import fields, pack, require, unwrap


def encode(prefix, version, outer):
    body = pack(version,outer)
    data = prefix+b"\xd5"+varint(len(body))+body
    return data[:18]+u32(len(data)-22)+data[22:]


def convert(data):
    prefix, outer = parse(data,"Kontakt 8 (Rust)",version=10)
    require(list(outer)==[1,2,30,32,50,52,54,55,56,53] and
            outer[50]==u32(8)+bytes(12) and outer[54]==b"Kontakt 8" and
            outer[52]==b"NTSVKik8ontakt 8","expected standalone Kontakt 8 VST3")
    native = fields(outer[53],1)
    require(list(native)==[1,3,2] and not native[2],"unexpected state layout")
    payload=native[3]
    require(payload.endswith(bytes(4)) and len(payload)<64*1024*1024-1024,"unknown state")
    envelope=b"SSV3\x01"+u32(len(payload))+payload+bytes(4)
    plain=encode(prefix,8,{k:outer[k] for k in (2,50,52,54,55,56)})
    generated=parse(bridge(plain,component_state=envelope))[1]
    require(unwrap(fields(generated[53],1)[3],outer)==payload+bytes(4),"state mismatch")
    outer.update(generated)
    return encode(prefix,10,outer)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source",type=Path)
    parser.add_argument("destination",type=Path)
    args=parser.parse_args()
    require(args.destination.suffix.lower()==".fst","expected .fst output")
    result=convert(args.source.read_bytes())
    with args.destination.open("xb") as stream:
        stream.write(result)
