"""Inspect a completed test-effect capture and reject recordings with lost frames."""
import argparse
from pathlib import Path
import struct
import wave
import xml.etree.ElementTree as ET


def capture_metadata(path):
    with path.open("rb") as stream:
        header = stream.read(12)
        if len(header) != 12 or header[:4] != b"RIFF" or header[8:] != b"WAVE":
            raise ValueError("Invalid or unfinished capture")
        end = 8 + struct.unpack_from("<I", header, 4)[0]
        if end != path.stat().st_size:
            raise ValueError("RIFF size does not match file")
        metadata = None
        while stream.tell() < end:
            chunk = stream.read(8)
            if len(chunk) != 8:
                raise ValueError("Truncated chunk")
            tag, size = struct.unpack("<4sI", chunk)
            if stream.tell() + size + size % 2 > end:
                raise ValueError("Invalid chunk size")
            if tag == b"flcp":
                if size != 16 or metadata is not None:
                    raise ValueError("Invalid capture metadata")
                metadata = struct.unpack("<QQ", stream.read(16))
            else:
                stream.seek(size, 1)
            if size % 2:
                stream.seek(1, 1)
        if metadata is None or metadata[0]:
            raise ValueError("Missing metadata or capture lost frames")
        return metadata[1]


def analyze(path, threshold=0.0001):
    if not 0 < threshold <= 2:
        raise ValueError("Threshold must be in (0, 2]")
    recorded = capture_metadata(path)
    with wave.open(str(path), "rb") as wav:
        if wav.getnchannels() != 2 or wav.getsampwidth() != 4 or wav.getcomptype() != "NONE":
            raise ValueError("Expected stereo 32-bit PCM")
        if wav.getnframes() != recorded:
            raise ValueError("Frame count mismatch")
        root = ET.Element("fixture-capture", version="1", sample_rate=str(wav.getframerate()),
                          frames=str(recorded), dropped_frames="0", threshold=str(threshold))
        previous = [0.0, 0.0]
        peaks = [0.0, 0.0]
        edges = 0
        position = 0
        while data := wav.readframes(4096):
            for left, right in struct.iter_unpack("<ii", data):
                samples = (left / 2147483648, right / 2147483648)
                for channel, sample in enumerate(samples):
                    peaks[channel] = max(peaks[channel], abs(sample))
                    delta = sample - previous[channel]
                    if abs(delta) > threshold:
                        if edges < 128:
                            ET.SubElement(root, "edge", channel=("left", "right")[channel],
                                          frame=str(position), delta=f"{delta:.10g}")
                        edges += 1
                    previous[channel] = sample
                position += 1
        root.set("peak_left", f"{peaks[0]:.10g}")
        root.set("peak_right", f"{peaks[1]:.10g}")
        root.set("edge_count", str(edges))
        root.set("edges_truncated", str(edges > 128).lower())
        ET.indent(root)
        return root


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    parser.add_argument("--threshold", type=float, default=0.0001)
    args = parser.parse_args()
    try:
        print(ET.tostring(analyze(args.capture, args.threshold), encoding="unicode"))
    except (OSError, ValueError, wave.Error) as error:
        parser.exit(2, f"{error}\n")
