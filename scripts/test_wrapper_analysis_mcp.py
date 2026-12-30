"""Exercise MCP framing and read-only trace access."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
import xml.etree.ElementTree as ET

from test_wrapper_analysis import LINE
from wrapper_analysis_mcp import read_analysis, response


class McpTests(unittest.TestCase):
    def test_stdio_session(self):
        with TemporaryDirectory() as directory:
            trace = Path(directory) / "trace.txt"
            trace.write_text(LINE + "\n", encoding="utf-8")
            requests = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                 "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                            "clientInfo": {"name": "test", "version": "1"}}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                 "params": {"name": "read_wrapper_analysis", "arguments": {"pid": 42}}},
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                 "params": {"name": "read_wrapper_analysis", "arguments": {"trace": "other"}}},
            ]
            flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
            proc = subprocess.run(
                [sys.executable, str(Path(__file__).with_name("wrapper_analysis_mcp.py")),
                 "--trace", str(trace)], input="".join(json.dumps(r) + "\n" for r in requests),
                capture_output=True, text=True, timeout=15, creationflags=flags, check=True)
            replies = [json.loads(line) for line in proc.stdout.splitlines()]
            self.assertEqual([r["id"] for r in replies], [1, 2, 3, 4])
            self.assertEqual(replies[0]["result"]["protocolVersion"], "2025-06-18")
            self.assertEqual(replies[1]["result"]["tools"][0]["name"], "read_wrapper_analysis")
            xml = ET.fromstring(replies[2]["result"]["content"][0]["text"])
            self.assertEqual(xml.find("instance").get("frames"), "128")
            self.assertTrue(replies[3]["result"]["isError"])

    def test_errors(self):
        with TemporaryDirectory() as directory:
            trace = Path(directory) / "missing.txt"
            with self.assertRaises(ValueError):
                read_analysis(trace, {"pid": True})
            reply = response({"jsonrpc": "2.0", "id": 1, "method": "unknown"}, trace)
            self.assertEqual(reply["error"]["code"], -32601)


if __name__ == "__main__":
    unittest.main()
