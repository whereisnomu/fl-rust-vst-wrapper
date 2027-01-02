"""Summarize bounded diagnostic fixture traces; does not infer audio causality."""
import collections
from bisect import bisect_right
import json
from pathlib import Path
import sys
import wave


def read_trace(path):
    lines = path.read_text(encoding="utf-8").splitlines()
    header = dict(item.split("=", 1) for item in lines[0].split())
    count, dropped = int(header["count"]), int(header["dropped"])
    records = []
    for expected, line in enumerate(lines[1:]):
        index, kind, frame, value = line.split()
        if int(index) != expected or int(kind) not in range(1, 9):
            raise ValueError(f"Incomplete or invalid trace: {path}")
        records.append((int(kind), int(frame), float(value)))
    if len(records) != count - dropped:
        raise ValueError(f"Incomplete trace: {path}")
    return header, records


def summarize(path):
    header, records = read_trace(path)
    count, dropped = int(header["count"]), int(header["dropped"])
    # Require completed processor store, completed controller store, then the
    # beginning and end of the next processor load, in that exact order.
    previous = controller = None
    reading = False
    examples = []
    for index, (kind, _, value) in enumerate(records):
        if kind == 5:
            previous, controller, reading = value, None, False
        elif kind == 1:
            reading = True
        elif kind == 7 and previous is not None and not reading:
            controller = value
        elif kind == 2 and previous is not None and controller is not None and controller != previous and value == controller:
            examples.append({"record": index, "previous": previous, "controller": controller, "read": value})
            previous = None
    return {"file": str(path), "count": count, "dropped": dropped,
            "kinds": dict(sorted(collections.Counter(k for k, _, _ in records).items())),
            "controller_between_blocks": len(examples), "examples": examples[:3]}


def compare_envelopes(native, wrapped, native_pcm, wrapped_pcm, channels):
    """Compare frame-aligned gain events against interleaved PCM16 samples."""
    if channels < 1 or len(native_pcm) != len(wrapped_pcm) or len(native_pcm) % channels:
        raise ValueError("Incompatible PCM")
    paths = []
    for header, rows in (native, wrapped):
        if header.get("version") != "2" or int(header["dropped"]):
            raise ValueError("Complete version 2 traces are required")
        anchors = [frame for kind, frame, _ in rows if kind == 8]
        if not anchors:
            raise ValueError("Missing input signal marker")
        anchor = min(anchors)
        events = sorted((frame - anchor, index, value) for index, (kind, frame, value) in enumerate(rows) if kind in (2, 3))
        if not events:
            raise ValueError("Missing processor gain events")
        paths.append((events, [event[0] for event in events]))
    counts = collections.Counter()
    for frame in range(len(native_pcm) // channels):
        gain = []
        for events, positions in paths:
            index = bisect_right(positions, frame) - 1
            if index < 0:
                raise ValueError("Gain is unknown at start of comparison")
            gain.append(events[index][2])
        gain_diff = abs(gain[0] - gain[1]) > 1e-6
        at = frame * channels
        pcm_diff = native_pcm[at:at + channels] != wrapped_pcm[at:at + channels]
        counts[(gain_diff, pcm_diff)] += 1
    return {f"gain_{'diff' if gain else 'same'}_pcm_{'diff' if pcm else 'same'}": counts[(gain, pcm)]
            for gain in (False, True) for pcm in (False, True)}


def compare_profile(profile):
    traces, audio = [], []
    for mode in ("native", "wrapped"):
        candidates = [read_trace(path) for path in (profile / f"{mode}-auto-shared-gain-traces").glob("*.log")]
        candidates = [item for item in candidates if sum(kind == 3 for kind, _, _ in item[1]) >= 10]
        if len(candidates) != 1:
            raise ValueError(f"Expected exactly one automated {mode} fixture")
        traces.append(candidates[0])
        with wave.open(str(profile / f"{mode}-auto-shared.wav"), "rb") as wav:
            if wav.getsampwidth() != 2 or wav.getnchannels() != 2:
                raise ValueError("Expected stereo PCM16")
            params = wav.getparams()
            data = wav.readframes(min(wav.getnframes(), 50000))
            import struct
            audio.append((params, struct.unpack(f"<{len(data) // 2}h", data)))
    if audio[0][0] != audio[1][0]:
        raise ValueError("WAV formats differ")
    return compare_envelopes(traces[0], traces[1], audio[0][1], audio[1][1], 2)


if __name__ == "__main__":
    paths = sorted(Path(sys.argv[1]).glob("*gain-traces/*.log"))
    if not paths:
        raise SystemExit("No diagnostic traces found")
    if "--compare-audio" in sys.argv[2:]:
        print(json.dumps(compare_profile(Path(sys.argv[1])), indent=2))
    else:
        print(json.dumps([summarize(path) for path in paths], indent=2))
