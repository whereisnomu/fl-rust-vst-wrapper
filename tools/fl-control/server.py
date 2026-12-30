"""Local, newline-delimited MCP server. No FL installation or network required."""
import argparse
import json
import math
import os
from pathlib import Path
import struct
import sys
import time
import uuid
import wave

MAX_BYTES = 256 * 1024 * 1024


def analyze_wav(root, name):
    if not isinstance(name, str) or not name or Path(name).is_absolute():
        raise ValueError("Expected a relative WAV path")
    root = Path(root).resolve(strict=True)
    path = (root / name).resolve(strict=True)
    if not path.is_relative_to(root) or not path.is_file() or path.suffix.lower() != ".wav":
        raise ValueError("WAV must be inside the configured root")
    if path.stat().st_size > MAX_BYTES:
        raise ValueError("WAV exceeds size limit")
    with wave.open(str(path), "rb") as wav:
        channels, width, rate, frames, compression, _ = wav.getparams()
        if compression != "NONE" or width not in (1, 2, 3, 4):
            raise ValueError("Only 8/16/24/32-bit integer PCM is supported")
        if not 1 <= channels <= 8 or rate <= 0 or frames * channels * width > MAX_BYTES:
            raise ValueError("Invalid or oversized WAV")
        peaks, squares, sums, clips = ([0.0] * channels for _ in range(4))
        count = 0
        scale = 1 << (width * 8 - 1)
        while count < frames:
            data = wav.readframes(min(4096, frames - count))
            if not data or len(data) % (channels * width):
                raise ValueError("Truncated WAV")
            for offset in range(0, len(data), width):
                channel = (offset // width) % channels
                raw = int.from_bytes(data[offset:offset + width], "little", signed=width != 1)
                if width == 1:
                    raw -= 128
                value = raw / scale
                peaks[channel] = max(peaks[channel], abs(value))
                squares[channel] += value * value
                sums[channel] += value
                clips[channel] += int(raw == -scale or raw == scale - 1)
            count += len(data) // (channels * width)
        if not count:
            raise ValueError("Empty WAV")
    def db(value):
        return round(20 * math.log10(value), 3) if value > 0 else None
    return {
        "sample_rate": rate, "frames": count, "duration_seconds": round(count / rate, 6),
        "bits": width * 8,
        "channels": [
            {"peak_dbfs": db(peaks[i]), "rms_dbfs": db(math.sqrt(squares[i] / count)),
             "dc": round(sums[i] / count, 8), "full_scale_samples": int(clips[i])}
            for i in range(channels)
        ],
    }


def bridge_call(directory, action, allow_transport=False, timeout=3.0):
    if action not in ("status", "play", "stop"):
        raise ValueError("Unknown action")
    if action != "status" and not allow_transport:
        raise ValueError("Transport changes are disabled")
    directory = Path(directory).resolve(strict=True)
    lock = directory / "client.lock"
    request = directory / "request.json"
    response = directory / "response.json"
    token = uuid.uuid4().hex
    fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    os.close(fd)
    try:
        if request.exists():
            raise ValueError("Bridge has a pending request; inspect it before retrying")
        temp = directory / ("request-" + token + ".tmp")
        try:
            with temp.open("x", encoding="utf-8") as f:
                json.dump({"id": token, "action": action}, f)
            os.replace(temp, request)
        finally:
            temp.unlink(missing_ok=True)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                with response.open("r", encoding="utf-8") as f:
                    result = json.load(f)
                if result.get("id") == token:
                    return result
            except (FileNotFoundError, json.JSONDecodeError, PermissionError):
                pass
            time.sleep(0.05)
        # A request already claimed by FL may still execute. Do not retry automatically.
        try:
            with request.open("r", encoding="utf-8") as f:
                pending = json.load(f)
            if pending.get("id") == token:
                request.unlink(missing_ok=True)
        except (FileNotFoundError, json.JSONDecodeError, PermissionError):
            pass
        raise TimeoutError("FL bridge timed out; action may have executed")
    finally:
        lock.unlink(missing_ok=True)


TOOLS = [
    {"name": "analyze_wav", "description": "Analyze integer PCM WAV within the configured directory.",
     "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}},
                     "required": ["path"], "additionalProperties": False}},
    {"name": "fl_transport", "description": "Query FL transport, or play/stop when explicitly enabled.",
     "inputSchema": {"type": "object", "properties": {"action": {"enum": ["status", "play", "stop"]}},
                     "required": ["action"], "additionalProperties": False}},
]


def serve(root, mailbox, allow_transport):
    for line in sys.stdin:
        try:
            msg = json.loads(line)
            if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
                raise ValueError("Invalid JSON-RPC request")
        except (ValueError, json.JSONDecodeError):
            print(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Invalid JSON-RPC"}}), flush=True)
            continue
        if "id" not in msg:
            continue
        ident, method = msg["id"], msg.get("method")
        try:
            if method == "initialize":
                requested = msg.get("params", {}).get("protocolVersion")
                version = requested if requested in ("2024-11-05", "2025-03-26", "2025-06-18") else "2025-06-18"
                result = {"protocolVersion": version, "capabilities": {"tools": {}},
                          "serverInfo": {"name": "fl-control-local", "version": "0.1.0"}}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "tools/call":
                params = msg.get("params", {})
                args = params.get("arguments", {})
                try:
                    if params.get("name") == "analyze_wav":
                        value = analyze_wav(root, args["path"])
                    elif params.get("name") == "fl_transport":
                        if mailbox is None:
                            raise ValueError("FL bridge is not configured")
                        value = bridge_call(mailbox, args["action"], allow_transport)
                    else:
                        raise ValueError("Unknown tool")
                    result = {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}]}
                except (ValueError, OSError, KeyError, TypeError, wave.Error, EOFError) as exc:
                    result = {"isError": True, "content": [{"type": "text", "text": str(exc)}]}
            else:
                print(json.dumps({"jsonrpc": "2.0", "id": ident, "error": {"code": -32601, "message": "Method not found"}}), flush=True)
                continue
            print(json.dumps({"jsonrpc": "2.0", "id": ident, "result": result}, ensure_ascii=False), flush=True)
        except (AttributeError, TypeError, ValueError):
            print(json.dumps({"jsonrpc": "2.0", "id": ident, "error": {"code": -32602, "message": "Invalid parameters"}}), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True, help="Directory containing allowed WAV files")
    parser.add_argument("--mailbox", help="Explicitly provisioned FL bridge directory")
    parser.add_argument("--allow-transport", action="store_true")
    args = parser.parse_args()
    serve(args.root, args.mailbox, args.allow_transport)
