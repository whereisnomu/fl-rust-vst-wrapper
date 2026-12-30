"""Read-only stdio MCP server for one explicitly configured wrapper trace."""
import argparse
import json
from pathlib import Path
import sys

from read_wrapper_analysis import latest_records, records_xml, tail_lines

VERSIONS = ("2025-06-18", "2025-03-26")
TOOL = {
    "name": "read_wrapper_analysis",
    "description": "Read latest cumulative output levels from the configured wrapper trace. "
                   "Records may be stale. This does not read the FL master.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "pid": {"type": "integer", "minimum": 1},
            "module": {"type": "string", "enum": ["instrument", "effect", "host"]},
            "trace_id": {"type": "integer", "minimum": 1},
        },
        "additionalProperties": False,
    },
    "annotations": {"readOnlyHint": True, "destructiveHint": False,
                    "openWorldHint": False},
}


def read_analysis(path, arguments):
    if not isinstance(arguments, dict) or set(arguments) - {"pid", "module", "trace_id"}:
        raise ValueError("Invalid arguments")
    for key in ("pid", "trace_id"):
        if key in arguments and (type(arguments[key]) is not int or arguments[key] < 1):
            raise ValueError(f"{key} must be a positive integer")
    if "module" in arguments and arguments["module"] not in ("instrument", "effect", "host"):
        raise ValueError("Invalid module")
    with path.open("rb") as stream:
        records = latest_records(tail_lines(stream, 1048576), arguments.get("pid"),
                                 arguments.get("module"), arguments.get("trace_id"))
    if not records:
        raise ValueError("No matching complete analysis records in the last MiB")
    return records_xml(records)


def response(request, path):
    if not isinstance(request, dict) or request.get("jsonrpc") != "2.0":
        return {"jsonrpc": "2.0", "id": None,
                "error": {"code": -32600, "message": "Invalid request"}}
    if "id" not in request:
        return None
    ident = request["id"]

    def result(value):
        return {"jsonrpc": "2.0", "id": ident, "result": value}

    def error(code, message):
        return {"jsonrpc": "2.0", "id": ident, "error": {"code": code, "message": message}}

    method = request.get("method")
    params = request.get("params", {})
    if not isinstance(params, dict):
        return error(-32602, "Invalid params")
    if method == "initialize":
        version = params.get("protocolVersion")
        return result({"protocolVersion": version if version in VERSIONS else VERSIONS[0],
                       "capabilities": {"tools": {}},
                       "serverInfo": {"name": "wrapper-analysis", "version": "0.1.0"}})
    if method == "ping":
        return result({})
    if method == "tools/list":
        return result({"tools": [TOOL]})
    if method == "tools/call":
        if params.get("name") != TOOL["name"]:
            return error(-32602, "Unknown tool")
        try:
            xml = read_analysis(path, params.get("arguments", {}))
            return result({"content": [{"type": "text", "text": xml}], "isError": False})
        except (OSError, ValueError) as exc:
            return result({"content": [{"type": "text", "text": str(exc)}], "isError": True})
    return error(-32601, "Method not found")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trace", required=True, type=Path,
                        help="Absolute path of the trace to read")
    args = parser.parse_args()
    if not args.trace.is_absolute():
        parser.error("--trace must be absolute")
    source = sys.stdin.buffer
    sink = sys.stdout.buffer
    while True:
        line = source.readline(1048577)
        if not line:
            break
        if len(line) > 1048576:
            break
        try:
            request = json.loads(line)
            reply = response(request, args.trace)
        except (ValueError, UnicodeError):
            reply = {"jsonrpc": "2.0", "id": None,
                     "error": {"code": -32700, "message": "Parse error"}}
        if reply is not None:
            sink.write((json.dumps(reply, ensure_ascii=True) + "\n").encode("utf-8"))
            sink.flush()


if __name__ == "__main__":
    main()
