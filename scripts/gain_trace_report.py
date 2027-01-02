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


def differing_event_values(native, wrapped, tolerance=1e-6):
    """Find differing event values at matching signal-relative positions.

    Multiple events at a position retain trace order. Unmatched event counts
    are reported, not silently paired with a later point.
    """
    streams = []
    for header, rows in (native, wrapped):
        if header.get("version") != "2" or int(header["dropped"]):
            raise ValueError("Complete version 2 traces are required")
        anchors = [frame for kind, frame, _ in rows if kind == 8]
        if not anchors:
            raise ValueError("Missing input signal marker")
        anchor = min(anchors)
        events = collections.defaultdict(list)
        for kind, frame, value in rows:
            if kind == 3 and frame >= anchor:
                events[frame - anchor].append(value)
        streams.append(events)
    result = []
    for frame in sorted(streams[0].keys() | streams[1].keys()):
        left, right = streams[0][frame], streams[1][frame]
        if len(left) != len(right) or any(abs(a - b) > tolerance for a, b in zip(left, right)):
            result.append({"relative_frame": frame, "native": left, "wrapped": right})
    return result


def profile_tag(repeat=False, trial=None):
    if trial is not None and (not isinstance(trial, str) or not trial.isascii()
                              or not trial.isdigit() or not 1 <= int(trial) <= 999
                              or str(int(trial)) != trial):
        raise ValueError("Trial must be an integer from 1 to 999 without leading zeros")
    return "-auto-shared" + ("-repeat" if repeat else "") + ("-trial-" + trial if trial else "")


def compare_profile(profile, repeat=False, trial=None):
    traces, audio = [], []
    tag = profile_tag(repeat, trial)
    for mode in ("native", "wrapped"):
        candidates = [read_trace(path) for path in (profile / f"{mode}{tag}-gain-traces").glob("*.log")]
        candidates = [item for item in candidates if sum(kind == 3 for kind, _, _ in item[1]) >= 10]
        if len(candidates) != 1:
            raise ValueError(f"Expected exactly one automated {mode} fixture")
        traces.append(candidates[0])
        with wave.open(str(profile / f"{mode}{tag}.wav"), "rb") as wav:
            if wav.getsampwidth() != 2 or wav.getnchannels() != 2:
                raise ValueError("Expected stereo PCM16")
            params = wav.getparams()
            data = wav.readframes(min(wav.getnframes(), 50000))
            import struct
            audio.append((params, struct.unpack(f"<{len(data) // 2}h", data)))
    if audio[0][0] != audio[1][0]:
        raise ValueError("WAV formats differ")
    return compare_envelopes(traces[0], traces[1], audio[0][1], audio[1][1], 2)


def explain_frame(trace, relative_frame):
    """Show trace records around a frame; record order is not a memory-order proof."""
    header, rows = trace
    if header.get("version") != "2" or int(header["dropped"]):
        raise ValueError("Complete version 2 trace required")
    anchors = [frame for kind, frame, _ in rows if kind == 8]
    if not anchors or relative_frame < 0:
        raise ValueError("Missing input marker or invalid frame")
    anchor = min(anchors)
    target = anchor + relative_frame
    reads = [(i, f, v) for i, (k, f, v) in enumerate(rows) if k == 2 and f <= target]
    if not reads:
        raise ValueError("No preceding processor read")
    index, frame, value = max(reads, key=lambda row: (row[1], row[0]))
    before = [(i, k, v) for i, (k, _, v) in enumerate(rows[:index]) if k in (5, 7)]
    events = [(i, f, v) for i, (k, f, v) in enumerate(rows) if k == 3 and frame <= f <= target]
    following = [(i, f, v) for i, (k, f, v) in enumerate(rows) if k == 3 and f > target]
    # This is a value match, not a correlation identifier: a later point may
    # coincidentally have the same normalized value.
    matching = [row for row in following if abs(row[2] - value) <= 1e-6]
    def update(row):
        i, kind, v = row
        return {"record": i, "kind": "processor_store" if kind == 5 else "controller_store", "value": v}
    def event(row):
        i, f, v = row
        return {"record": i, "relative_frame": f - anchor, "value": v}
    return {"anchor": anchor, "read": {"record": index, "relative_frame": frame - anchor, "value": value},
            "last_completed_store_in_trace": update(before[-1]) if before else None,
            "events_since_read": [event(row) for row in events],
            "next_event": event(min(following, key=lambda row: (row[1], row[0]))) if following else None,
            "next_matching_value_event": event(min(matching, key=lambda row: (row[1], row[0]))) if matching else None}


if __name__ == "__main__":
    trials = [arg.removeprefix("--trial=") for arg in sys.argv[2:] if arg.startswith("--trial=")]
    if len(trials) > 1:
        raise SystemExit("Specify at most one trial")
    trial = trials[0] if trials else None
    tag = profile_tag("--repeat" in sys.argv[2:], trial)
    paths = sorted(Path(sys.argv[1]).glob("*gain-traces/*.log"))
    if not paths:
        raise SystemExit("No diagnostic traces found")
    if "--event-differences" in sys.argv[2:]:
        traces = []
        for mode in ("native", "wrapped"):
            candidates = [read_trace(path) for path in (Path(sys.argv[1]) / f"{mode}{tag}-gain-traces").glob("*.log")]
            candidates = [item for item in candidates if sum(kind == 3 for kind, _, _ in item[1]) >= 10]
            if len(candidates) != 1:
                raise ValueError(f"Expected exactly one automated {mode} fixture")
            traces.append(candidates[0])
        print(json.dumps(differing_event_values(*traces), indent=2))
    elif "--explain-frame" in sys.argv[2:]:
        position = sys.argv.index("--explain-frame")
        frame = int(sys.argv[position + 1])
        result = {}
        for mode in ("native", "wrapped"):
            candidates = [read_trace(path) for path in (Path(sys.argv[1]) / f"{mode}{tag}-gain-traces").glob("*.log")]
            candidates = [item for item in candidates if sum(kind == 3 for kind, _, _ in item[1]) >= 10]
            if len(candidates) != 1:
                raise ValueError(f"Expected exactly one automated {mode} fixture")
            result[mode] = explain_frame(candidates[0], frame)
        print(json.dumps(result, indent=2))
    elif "--compare-audio" in sys.argv[2:]:
        print(json.dumps(compare_profile(Path(sys.argv[1]), repeat="--repeat" in sys.argv[2:], trial=trial), indent=2))
    else:
        print(json.dumps([summarize(path) for path in paths], indent=2))
