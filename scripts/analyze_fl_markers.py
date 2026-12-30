"""Compare separate and mixed FL marker captures without assuming PDC works."""
import argparse
from array import array
import math
from pathlib import Path
import statistics
import struct
import sys
import xml.etree.ElementTree as ET

EDGE_THRESHOLD = 0.0001
TOLERANCE = 0.00001


def read_stereo(path: Path):
    with path.open("rb") as stream:
        header = stream.read(12)
        if header[:4] != b"RIFF" or header[8:] != b"WAVE":
            raise ValueError(f"{path}: expected RIFF WAVE")
        fmt = data = None
        capture_tag = False
        while chunk := stream.read(8):
            if len(chunk) != 8:
                raise ValueError("Truncated chunk header")
            tag, size = struct.unpack("<4sI", chunk)
            content = stream.read(size)
            if len(content) != size:
                raise ValueError("Truncated chunk")
            if size % 2:
                stream.read(1)
            if tag == b"fmt ":
                fmt = content
            elif tag == b"data":
                data = content
            elif tag == b"flcp":
                capture_tag = True
    if not fmt or len(fmt) < 16 or data is None:
        raise ValueError("Missing format or audio data")
    encoding, channels, rate, _, _, bits = struct.unpack_from("<HHIIHH", fmt)
    if encoding not in (1, 3) or (channels, bits) != (2, 32) or len(data) % 8:
        raise ValueError("Expected stereo 32-bit PCM or IEEE float WAV")
    if capture_tag:
        from analyze_fixture_capture import capture_metadata
        if capture_metadata(path) != len(data) // 8:
            raise ValueError("Capture frame count mismatch")
    samples = array("f" if encoding == 3 else "i")
    samples.frombytes(data)
    if sys.byteorder != "little":
        samples.byteswap()
    if encoding == 1:
        samples = array("f", (sample / 2147483648 for sample in samples))
    if not all(map(math.isfinite, samples)):
        raise ValueError("Non-finite audio sample")
    return rate, samples[::2], samples[1::2]


def edges(samples):
    return [(i, samples[i] - (samples[i - 1] if i else 0)) for i in range(len(samples))
            if abs(samples[i] - (samples[i - 1] if i else 0)) > EDGE_THRESHOLD]


def signed_median(changes, positive):
    values = [delta for _, delta in changes if (delta > 0) == positive]
    if not values:
        raise ValueError("Capture has no marker edges of the expected sign")
    return statistics.median(values)


def analyze(direct: Path, wrapped: Path, mixed: Path):
    root = ET.Element("marker-analysis", version="1", edge_threshold=str(EDGE_THRESHOLD),
                      amplitude_tolerance=str(TOLERANCE))
    captures = {}
    for role, path in (("direct", direct), ("wrapped", wrapped), ("mixed", mixed)):
        rate, left, right = read_stereo(path)
        changes = edges(left)
        captures[role] = rate, changes
        item = ET.SubElement(root, "capture", role=role, file=path.name,
                             sample_rate=str(rate), frames=str(len(left)),
                             edges=str(len(changes)))
        ET.SubElement(item, "channel-difference", maximum_absolute=str(
            max((abs(a - b) for a, b in zip(left, right)), default=0)))
        for index, delta in changes:
            ET.SubElement(item, "edge", sample=str(index), delta=f"{delta:.10g}")
    if len({rate for rate, _ in captures.values()}) != 1:
        raise ValueError("Capture sample rates differ")
    d = signed_median(captures["direct"][1], True)
    w = signed_median(captures["wrapped"][1], False)
    m = signed_median(captures["mixed"][1], True)
    ET.SubElement(root, "amplitude-comparison", direct_positive=f"{d:.10g}",
                  wrapped_negative=f"{w:.10g}", mixed_positive=f"{m:.10g}",
                  sum_matches=str(abs(d + w - m) <= TOLERANCE).lower())
    ET.SubElement(root, "limitation").text = (
        "Separate recordings have independent time origins. Amplitude agreement is "
        "consistent with mixing the markers. This zero-injected-latency experiment "
        "does not establish host compensation for nonzero reported latency.")
    ET.indent(root)
    return root


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("direct", "wrapped", "mixed", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    ET.ElementTree(analyze(args.direct, args.wrapped, args.mixed)).write(
        args.output, encoding="utf-8", xml_declaration=True)
