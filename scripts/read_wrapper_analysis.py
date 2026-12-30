"""Read bounded, complete analysis records from a live wrapper trace."""
import argparse
import math
import re
import sys
import xml.etree.ElementTree as ET

RECORD = re.compile(
    r"unix_us=(\d+) pid=(\d+) trace=(\d+) elapsed_ms=([\d.]+) "
    r"analysis_v1 module=(instrument|effect|host) enabled=(true|false) frames=(\d+) "
    r"peak_l=([\d.]+) peak_r=([\d.]+) rms_l=([\d.]+) rms_r=([\d.]+) "
    r"dropped_blocks=(\d+) invalid_samples=(\d+)"
)
FIELDS = ("unix_us", "pid", "trace", "elapsed_ms", "module", "enabled", "frames",
          "peak_l", "peak_r", "rms_l", "rms_r", "dropped_blocks", "invalid_samples")


def parse_line(line):
    match = RECORD.fullmatch(line)
    if not match:
        return None
    fields = dict(zip(FIELDS, match.groups()))
    try:
        if not all(math.isfinite(float(fields[k])) for k in
                   ("elapsed_ms", "peak_l", "peak_r", "rms_l", "rms_r")):
            return None
    except ValueError:
        return None
    return fields


def tail_lines(stream, limit):
    stream.seek(0, 2)
    size = stream.tell()
    start = max(0, size - limit)
    if start:
        stream.seek(start - 1)
        previous = stream.read(1)
    else:
        previous = b"\n"
        stream.seek(0)
    data = stream.read(limit)
    if previous != b"\n":
        _, separator, data = data.partition(b"\n")
        if not separator:
            return []
    return [line.decode("utf-8", errors="replace") for line in data.split(b"\n")[:-1]]


def latest_records(lines, pid=None, module=None, trace=None):
    latest = {}
    for line in lines:
        record = parse_line(line.rstrip("\r"))
        if record is None:
            continue
        if pid is not None and record["pid"] != str(pid):
            continue
        if module is not None and record["module"] != module:
            continue
        if trace is not None and record["trace"] != str(trace):
            continue
        key = tuple(record[k] for k in ("pid", "module", "trace"))
        latest[key] = record
    return [latest[key] for key in sorted(latest)]


def records_xml(records):
    root = ET.Element("wrapper-analysis", version="1", instances=str(len(records)))
    for record in records:
        ET.SubElement(root, "instance", record)
    ET.indent(root)
    return ET.tostring(root, encoding="unicode")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trace", required=True, help="Wrapper trace file")
    parser.add_argument("--pid", type=int)
    parser.add_argument("--module", choices=("instrument", "effect", "host"))
    parser.add_argument("--trace-id", type=int)
    parser.add_argument("--max-bytes", type=int, default=1048576)
    args = parser.parse_args()
    if not 1 <= args.max_bytes <= 16777216:
        parser.error("--max-bytes must be between 1 and 16777216")
    try:
        with open(args.trace, "rb") as stream:
            records = latest_records(tail_lines(stream, args.max_bytes),
                                     args.pid, args.module, args.trace_id)
    except OSError as error:
        print(error, file=sys.stderr)
        return 2
    print(records_xml(records))
    return 0 if records else 2


if __name__ == "__main__":
    sys.exit(main())
