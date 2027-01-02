"""Reanalyse paired D-50 WAVs with 100 ms RMS windows and verified PCM hashes."""
import argparse
import hashlib
import math
import statistics
from pathlib import Path
import xml.etree.ElementTree as ET

from drum_pair import samples


def windows(track, size=4410):
    if size <= 0 or len(track) % 2:
        raise ValueError("Invalid stereo data or window size")
    peak = max(map(abs, track), default=0)
    result = []
    for start in range(0, len(track) // 2, size):
        part = track[2 * start:2 * (start + size)]
        if len(part) != size * 2:
            break
        rms = math.sqrt(sum(int(x) ** 2 for x in part) / len(part))
        result.append(rms / peak if peak else 0.0)
    return peak, result


def last_window(values, threshold):
    return next((i for i in range(len(values) - 1, -1, -1) if values[i] >= threshold), -1)


def analyze(folders):
    root = ET.Element("decay", rate="44100", window_frames="4410", normalization="stereo_peak")
    for folder in folders:
        source = ET.parse(folder / "roland-single.xml").getroot()
        if source.tag != "roland_single" or source.get("lead_ticks") != "24" or len(source) != 2:
            raise ValueError("Expected a complete single-note lead pair")
        case = ET.SubElement(root, "case", name=folder.name, setup_sha256=source.get("setup_sha256"))
        for row in source:
            mode = row.get("mode")
            if mode not in ("stock", "wrapped") or case.find(f"run[@mode='{mode}']") is not None:
                raise ValueError("Unexpected or duplicate route")
            track = samples(folder / mode / mode / "notes.wav")
            if hashlib.sha256(track.tobytes()).hexdigest() != row.get("pcm_sha256"):
                raise ValueError("PCM checksum mismatch")
            peak, rms = windows(track)
            ET.SubElement(case, "run", mode=mode, pcm_sha256=row.get("pcm_sha256"), peak=str(peak),
                          last_rms_1_percent_window=str(last_window(rms, .01)),
                          last_rms_2_percent_window=str(last_window(rms, .02)),
                          rms_1s_to_2s=",".join(f"{v:.6f}" for v in rms[10:20]))
    ET.indent(root)
    return root


def summarize(report):
    """Compare paired normalized RMS values, keeping each repeat visible."""
    if report.tag != "decay" or report.get("window_frames") != "4410":
        raise ValueError("Expected 100 ms decay windows")
    result = ET.Element("decay_comparison", metric="mean_normalized_rms",
                        from_seconds="1.5", to_seconds="2.0", rate="44100",
                        normalization="stereo_peak", input_rounding="six_decimal_places")
    values = {"stock": [], "wrapped": []}
    for case in report:
        if case.tag != "case" or not case.get("name") or len(case) != 2:
            raise ValueError("Expected named pairs")
        pair = {}
        hashes = {}
        for row in case:
            mode = row.get("mode")
            if row.tag != "run" or mode not in values or mode in pair:
                raise ValueError("Expected one run per route")
            rms = list(map(float, row.get("rms_1s_to_2s", "").split(",")))
            if len(rms) != 10 or any(not math.isfinite(x) or x < 0 for x in rms):
                raise ValueError("Invalid normalized RMS windows")
            pair[mode] = statistics.mean(rms[5:])
            hashes[mode] = row.get("pcm_sha256", "")
            values[mode].append(pair[mode])
        ET.SubElement(result, "pair", name=case.get("name"), setup_sha256=case.get("setup_sha256", ""),
                      stock_pcm_sha256=hashes["stock"], wrapped_pcm_sha256=hashes["wrapped"],
                      stock=f"{pair['stock']:.6f}", wrapped=f"{pair['wrapped']:.6f}",
                      difference=f"{pair['wrapped'] - pair['stock']:.6f}")
    if not values["stock"]:
        raise ValueError("Expected at least one pair")
    for mode, series in values.items():
        ET.SubElement(result, "range", mode=mode, minimum=f"{min(series):.6f}",
                      maximum=f"{max(series):.6f}", mean=f"{statistics.mean(series):.6f}")
    ET.indent(result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("folders", type=Path, nargs="+")
    parser.add_argument("--summary", action="store_true", help="compare paired RMS windows")
    args = parser.parse_args()
    report = analyze(args.folders)
    with args.output.open("xb") as out:
        ET.ElementTree(summarize(report) if args.summary else report).write(out, encoding="utf-8", xml_declaration=True)
