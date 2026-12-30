"""Measure split marker onsets in a mixed FL capture using solo references."""
import argparse
from pathlib import Path
import xml.etree.ElementTree as ET

from analyze_fl_markers import edges, read_stereo, signed_median


def onset_groups(samples, direct, wrapped, max_gap):
    if max_gap < 1 or direct <= 0 or wrapped >= 0:
        raise ValueError("Expected positive direct, negative wrapped and positive gap")
    tolerance = max(0.00001, abs(direct) * 0.02)
    close = lambda a, b: abs(a - b) <= tolerance
    changes = edges(samples)
    groups = []
    for edge in changes:
        if not groups or edge[0] - groups[-1][-1][0] > max_gap:
            groups.append([])
        groups[-1].append(edge)
    results = []
    for group in groups:
        start, end = group[0][0], group[-1][0]
        if not close(samples[start - 1] if start else 0, 0) or not close(samples[end], direct + wrapped):
            continue
        if len(group) == 1 and close(group[0][1], direct + wrapped):
            results.append(("coincident", start, None))
        elif len(group) == 2:
            (i, a), (j, b) = group
            if close(a, direct) and close(b, wrapped):
                results.append(("split", i, j - i))
            elif close(a, wrapped) and close(b, direct):
                results.append(("split", j, i - j))
    return results


def analyze(direct_path, wrapped_path, mixed_path, max_gap):
    captures = [read_stereo(path) for path in (direct_path, wrapped_path, mixed_path)]
    if len({rate for rate, _, _ in captures}) != 1:
        raise ValueError("Capture sample rates differ")
    direct = signed_median(edges(captures[0][1]), True)
    wrapped = signed_median(edges(captures[1][1]), False)
    results = onset_groups(captures[2][1], direct, wrapped, max_gap)
    root = ET.Element("marker-onsets", sample_rate=str(captures[0][0]), max_gap=str(max_gap),
                      direct_amplitude=f"{direct:.10g}", wrapped_amplitude=f"{wrapped:.10g}")
    for role, path in zip(("direct", "wrapped", "mixed"), (direct_path, wrapped_path, mixed_path)):
        ET.SubElement(root, "capture", role=role, file=path.name)
    for kind, sample, offset in results:
        attrs = {"kind": kind, "direct_sample": str(sample)}
        if offset is not None:
            attrs["wrapped_minus_direct_frames"] = str(offset)
        ET.SubElement(root, "onset", attrs)
    kinds = {kind for kind, _, _ in results}
    root.set("observation", "mixed" if len(kinds) > 1 else next(iter(kinds), "inconclusive"))
    ET.SubElement(root, "limitation").text = (
        "Onset alignment alone does not prove PDC. Confirm nonzero reported latency, "
        "identical MIDI timing and routing, and compare with PDC disabled.")
    ET.indent(root)
    return root


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("direct", "wrapped", "mixed", "output"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--max-gap", type=int, default=4096)
    args = parser.parse_args()
    ET.ElementTree(analyze(args.direct, args.wrapped, args.mixed, args.max_gap)).write(
        args.output, encoding="utf-8", xml_declaration=True)
