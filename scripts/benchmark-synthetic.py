"""Compare a synthetic VST3 directly and through the Rust wrapper in the same probe.

This does not run FL Studio or measure its native wrapper. Build with scripts/build.ps1 first.
"""
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
from statistics import median
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
PROBE = ROOT / "target/release/fl-probe.exe"
FIXTURE = ROOT / "dist/FL Wrapper Test Effect.vst3"
WRAPPER = ROOT / "dist/FL Rust Wrapper Effect.vst3"
FLAGS = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def parse_result(stdout):
    def field(name, pattern=r"[\d.]+"):
        match = re.search(rf"\b{re.escape(name)}=({pattern})", stdout)
        if not match:
            raise ValueError(f"Missing {name}")
        return match.group(1)

    if "status=Running" not in stdout or "final_status=Stopped" not in stdout:
        raise ValueError("Plugin did not start and stop successfully")
    if abs(float(field("automated_peak")) - float(field("expected"))) > 0.002:
        raise ValueError("Automation mismatch")
    if abs(float(field("restored_parameter")) - 0.25) > 0.001:
        raise ValueError("State restoration mismatch")
    measured = int(field("warm_measured_signal_delay_frames", r"Some\(\d+\)")[5:-1])
    reported = int(field("reported_frames"))
    if reported != int(field("latency_frames")):
        raise ValueError("Inconsistent reported latency")
    return {
        "load_ms": float(field("load_ms")),
        "first_signal_wall_ms": float(field("first_signal_wall_ms")),
        "latency_frames": int(field("latency_frames")),
        "measured_signal_delay_frames": measured,
        "stopped_ms": float(field("stopped_ms")),
        "drop_return_ms": float(field("drop_return_ms")),
        "non_processed_callbacks": int(field("non_processed_callbacks")),
    }


def run_case(mode, block, delay):
    args = [str(PROBE), str(FIXTURE), "--fixture", "--effect"]
    if block == 128:
        args.append("--block128")
    if mode == "wrapped":
        args.extend(["--wrapped", str(WRAPPER)])
    env = os.environ.copy()
    for key in list(env):
        if key.startswith(("FL_FIXTURE_", "FL_WRAPPER_")):
            del env[key]
    env["FL_FIXTURE_LATENCY"] = str(delay)
    process = subprocess.Popen(args, cwd=ROOT, env=env, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, creationflags=FLAGS)
    try:
        out, err = process.communicate(timeout=60)
    except subprocess.TimeoutExpired:
        # Only terminate this benchmark process and its descendants.
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                       capture_output=True, creationflags=FLAGS, timeout=15)
        process.communicate(timeout=15)
        raise RuntimeError("Probe timed out") from None
    if process.returncode:
        raise RuntimeError(f"Probe exited {process.returncode}: {err.strip()} {out.strip()}")
    result = parse_result(out)
    if result["latency_frames"] <= 0 or result["first_signal_wall_ms"] <= 0:
        raise ValueError("Invalid signal timing")
    return result


def summarize(rows):
    keys = rows[0].keys()
    return {key: {"median": median(r[key] for r in rows),
                  "min": min(r[key] for r in rows), "max": max(r[key] for r in rows)}
            for key in keys}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--output", type=Path, default=ROOT / "target/synthetic-benchmark.json")
    args = parser.parse_args()
    if os.name != "nt" or not 1 <= args.runs <= 30:
        parser.error("Windows and 1–30 runs are required")
    for path in (PROBE, FIXTURE, WRAPPER):
        if not path.exists():
            parser.error(f"Missing {path}; build with scripts/build.ps1 first")
    report = {"date": datetime.now().astimezone().isoformat(), "sample_rate": 48000,
              "scope": "Same external probe: direct synthetic VST3 vs Rust wrapper; not FL Studio",
              "os_cache": "uncontrolled", "runs_per_mode": args.runs, "cases": []}
    for block in (128, 256):
        for delay in (0, 512):
            samples = {"direct": [], "wrapped": []}
            for index in range(args.runs):
                for mode in (("direct", "wrapped") if index % 2 == 0 else ("wrapped", "direct")):
                    samples[mode].append(run_case(mode, block, delay))
            summary = {mode: summarize(rows) for mode, rows in samples.items()}
            report["cases"].append({"block_frames": block, "fixture_delay_frames": delay,
                                    "samples": samples, "summary": summary})
            print(f"block={block} fixture_delay={delay}", flush=True)
            for mode in samples:
                print(mode, {k: v["median"] for k, v in summary[mode].items()}, flush=True)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Report: {args.output}")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError, OSError) as exc:
        print(f"Benchmark failed: {exc}", file=sys.stderr)
        sys.exit(1)
