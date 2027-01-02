"""Prepare paired effect projects from one pinned, previously created FL lab project.

This only constructs FLP bytes; successful construction is not proof of loading
or correct routing. Inspect actual loaded modules and sound in FL separately.
"""
import argparse
import hashlib
import io
import json
import struct
import zipfile
from pathlib import Path

import menu_bridge as menu
import recover_native as recovery

ROOT = Path(__file__).resolve().parents[1]
SOURCE_SHA256 = "a2cf0a6cdd31d5befed21464798c7c17348d9b6b15330d48de7ba8633d6b93e5"
FIXTURE_CID = bytes.fromhex("53544c4610540201a174824101000002")
INSTRUMENT_CID = bytes.fromhex("53544c4610540101a174824101000001")
GAIN_CID = bytes.fromhex("5116aba77200cc4400e35a8d00748379")
MARKER = b"\xc9\x1e" + "Fruity Wrapper\0".encode("utf-16le") + b"\xd4\x34"


def plugin_events(data):
    """Decode the known wrapper events in the pinned laboratory project."""
    found = []
    start = 22
    while (start := data.find(MARKER, start)) >= 0:
        title = start + len(MARKER) + 52
        tail = title + (2 + data[title + 1] if data[title] == 203 else 0)
        event = tail + 12
        if data[event] != 213:
            raise ValueError("Unexpected plugin event")
        pos = event + 1
        size = shift = 0
        while True:
            byte = data[pos]
            pos += 1
            size |= (byte & 127) << shift
            shift += 7
            if not byte & 128:
                break
            if shift > 28:
                raise ValueError("Invalid event length")
        end = pos + size
        outer = recovery.fields(data[pos:end], 13)
        found.append((event, end, outer))
        start = end
    return found


def fixture_events(data):
    """Find exactly two known native fixture mixer events."""
    found = [(event, end, outer) for event, end, outer in plugin_events(data)
             if outer.get(52) == FIXTURE_CID and outer.get(50) == menu.u32(7) + bytes(12)]
    if len(found) != 2:
        raise ValueError(f"Expected two native fixture effects, found {len(found)}")
    return found


def fixture_event(data):
    return fixture_events(data)[0]


def make_project(source, favourite, target, wrapper, wrapped, all_effects=False, gain=None):
    if hashlib.sha256(source).hexdigest() != SOURCE_SHA256:
        raise ValueError("Expected the pinned lab FLP")
    if gain is not None and not wrapped:
        raise ValueError("Gain override requires wrapped fixture state")
    if isinstance(gain, tuple) and (not all_effects or len(gain) != 2):
        raise ValueError("Independent gains require exactly two effects")
    prefix, fields = menu.parse(favourite)
    if (fields.get(52) not in (FIXTURE_CID, bytes(16))
            or fields.get(54) != b"FL Wrapper Test Effect"
            or fields.get(50) != menu.u32(7) + bytes(12)):
        raise ValueError("Expected the native fixture effect favourite")
    fields[52] = FIXTURE_CID
    target, wrapper = target.resolve(strict=True), wrapper.resolve(strict=True)
    fields[55] = str(target).encode("utf-8")
    events = fixture_events(source)
    if not all_effects:
        events = events[:1]
    result = source
    for index, (event, end, outer) in reversed(list(enumerate(events))):
        inner = recovery.fields(outer[53], 1)
        if len(inner.get(3, b"")) != 8 or inner.get(2) != b"":
            raise ValueError("Unexpected fixture state")
        value = gain[index] if isinstance(gain, tuple) else gain
        if value is not None:
            if not 0.0 <= value <= 1.0:
                raise ValueError("Gain must be between 0 and 1")
            inner[3] = struct.pack("<d", value)
        if wrapped:
            state = b"SSV3\x01" + menu.u32(len(inner[3])) + inner[3] + menu.u32(0)
            body = menu.u32(8) + b"".join(menu.chunk(k, v) for k, v in fields.items())
            fst = prefix + b"\xd5" + menu.varint(len(body)) + body
            fst = fst[:18] + menu.u32(len(fst) - 22) + fst[22:]
            _, converted = menu.parse(menu.bridge(fst, module=wrapper, component_state=state))
            for key in (52, 54, 55, 56, 53):
                outer[key] = converted[key]
        else:
            outer[55] = str(target / "Contents/x86_64-win" / target.name).encode("utf-8")
        body = recovery.pack(13, outer)
        result = result[:event + 1] + menu.varint(len(body)) + body + result[end:]
    return result[:18] + menu.u32(len(result) - 22) + result[22:]


def gain_state(data, value):
    """Change the pinned kHs Gain lab state in a disposable project only."""
    matches = [(event, end, outer) for event, end, outer in plugin_events(data)
               if outer.get(52) == GAIN_CID and outer.get(54) == b"kHs Gain"]
    if len(matches) != 1 or value not in ("0", "1"):
        raise ValueError("Expected one kHs Gain and an allowed control value")
    event, end, outer = matches[0]
    inner = recovery.fields(outer[53], 1)
    old = inner[3]
    if len(old) < 8 or old[:4] != menu.u32(1) or old[4:8] != menu.u32(len(old) - 8):
        raise ValueError("Unexpected kHs Gain archive")
    with zipfile.ZipFile(io.BytesIO(old[8:])) as archive:
        if archive.namelist() != ["state.json"]:
            raise ValueError("Unexpected kHs Gain archive members")
        info = archive.getinfo("state.json")
        content = archive.read(info)
    model = json.loads(content)["model"]
    if model.get("mode") != "decibel" or model.get("gain") != "0.5" or content.count(b'"gain": "0.5"') != 1:
        raise ValueError("Unexpected kHs Gain model")
    content = content.replace(b'"gain": "0.5"', b'"gain": "' + value.encode() + b'"', 1)
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr(info, content)
    compressed = stream.getvalue()
    inner[3] = menu.u32(1) + menu.u32(len(compressed)) + compressed
    outer[53] = recovery.pack(1, inner)
    body = recovery.pack(13, outer)
    result = data[:event + 1] + menu.varint(len(body)) + body + data[end:]
    return result[:18] + menu.u32(len(result) - 22) + result[22:]


def wrap_gain(data, favourite, wrapper):
    """Wrap only the known kHs Gain instance, retaining its component state."""
    matches = [(event, end, outer) for event, end, outer in plugin_events(data)
               if outer.get(52) == GAIN_CID and outer.get(54) == b"kHs Gain"]
    if len(matches) != 1:
        raise ValueError(f"Expected one kHs Gain, found {len(matches)}")
    _, fields = menu.parse(favourite)
    if fields.get(52) != GAIN_CID or fields.get(54) != b"kHs Gain" or fields.get(50) != menu.u32(7) + bytes(12):
        raise ValueError("Expected the native kHs Gain favourite")
    event, end, outer = matches[0]
    inner = recovery.fields(outer[53], 1)
    if not inner.get(3) or inner.get(2) != b"":
        raise ValueError("Unexpected kHs Gain state")
    state = b"SSV3\x01" + menu.u32(len(inner[3])) + inner[3] + menu.u32(0)
    _, converted = menu.parse(menu.bridge(favourite, module=wrapper.resolve(strict=True), component_state=state))
    for key in (52, 54, 55, 56, 53):
        outer[key] = converted[key]
    body = recovery.pack(13, outer)
    result = data[:event + 1] + menu.varint(len(body)) + body + data[end:]
    return result[:18] + menu.u32(len(result) - 22) + result[22:]


def replace_odin(data, favourite, target, wrapper):
    """Replace only the lab's Odin source with our deterministic fixture."""
    matches = []
    for event, end, outer in plugin_events(data):
        if outer.get(52) != menu.CID or 53 not in outer:
            continue
        inner = recovery.fields(outer[53], 1)
        if b"Odin III.vst3" in inner.get(3, b""):
            matches.append((event, end, outer, inner))
    if len(matches) != 1:
        raise ValueError(f"Expected one Odin instrument, found {len(matches)}")
    prefix, fields = menu.parse(favourite)
    if fields.get(54) != b"FL Wrapper Test" or fields.get(50) != menu.u32(8) + bytes(12):
        raise ValueError("Expected the fixture instrument favourite")
    fields[52] = INSTRUMENT_CID
    fields[55] = str(target.resolve(strict=True)).encode("utf-8")
    body = menu.u32(8) + b"".join(menu.chunk(k, v) for k, v in fields.items())
    fst = prefix + b"\xd5" + menu.varint(len(body)) + body
    fst = fst[:18] + menu.u32(len(fst) - 22) + fst[22:]
    _, converted = menu.parse(menu.bridge(fst, module=wrapper.resolve(strict=True)))
    event, end, outer, inner = matches[0]
    inner[3] = recovery.fields(converted[53], 1)[3]
    outer[53] = recovery.pack(1, inner)
    outer[55] = converted[55]
    body = recovery.pack(13, outer)
    result = data[:event + 1] + menu.varint(len(body)) + body + data[end:]
    return result[:18] + menu.u32(len(result) - 22) + result[22:]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("source", "favourite", "target", "wrapper", "output"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--wrapped", action="store_true")
    args = parser.parse_args()
    output = args.output.resolve()
    if not output.is_relative_to((ROOT / "target").resolve()) or output.suffix.lower() != ".flp":
        parser.error("Output must be a new FLP inside target")
    data = make_project(args.source.read_bytes(), args.favourite.read_bytes(),
                        args.target, args.wrapper, args.wrapped)
    with output.open("xb") as stream:
        stream.write(data)
    print(f"sha256={hashlib.sha256(data).hexdigest()} wrapped={args.wrapped}")


if __name__ == "__main__":
    main()
