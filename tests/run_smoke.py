"""End-to-end smoke test: mock OpenAI-compatible API + a real MCP server.

Run: python tests/run_smoke.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PORT = 8765
BASE = f"http://127.0.0.1:{PORT}/v1"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # silence
        pass

    def _json(self, obj, status=200):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/v1/models":
            if self.headers.get("Authorization") != "Bearer test-key":
                return self._json({"error": "bad key"}, 401)
            return self._json({"data": [{"id": "mock-1"}, {"id": "mock-2"}]})
        self._json({"error": "not found"}, 404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        payload = json.loads(self.rfile.read(length) or b"{}")
        messages = payload.get("messages", [])
        has_tool_result = any(m.get("role") == "tool" for m in messages)
        tools = payload.get("tools") or []
        tool_names = [t["function"]["name"] for t in tools]

        def sse(obj):
            self.wfile.write(f"data: {json.dumps(obj)}\n\n".encode())

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        if not has_tool_result:
            # First turn: stream some reasoning, then call a tool
            # (prefer the MCP one if offered).
            if "mcp__demo__add" in tool_names:
                name, args = "mcp__demo__add", {"a": 2, "b": 3}
            else:
                name, args = "execute_python", {"code": "print(2+2)"}
            sse({"choices": [{"delta": {"reasoning_content": "let me compute this step by step"}, "finish_reason": None}]})
            sse({"choices": [{"delta": {"tool_calls": [
                {"index": 0, "id": "call_1", "function": {"name": name, "arguments": ""}}
            ]}, "finish_reason": None}]})
            sse({"choices": [{"delta": {"tool_calls": [
                {"index": 0, "function": {"arguments": json.dumps(args)}}
            ]}, "finish_reason": None}]})
            sse({"choices": [{"delta": {}, "finish_reason": "tool_calls"}]})
        else:
            result = next(m["content"] for m in messages if m.get("role") == "tool")
            sse({"choices": [{"delta": {"content": f"tool said: {result.strip()}"}, "finish_reason": None}]})
            sse({"choices": [{"delta": {}, "finish_reason": "stop"}]})
        self.wfile.write(b"data: [DONE]\n\n")


def main() -> int:
    server = HTTPServer(("127.0.0.1", PORT), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    home = tempfile.mkdtemp(prefix="cliai-test-")
    env = {**os.environ, "CLIAI_HOME": home}
    (Path(home) / "config.json").write_text(json.dumps({
        "base_url": BASE, "api_key": "test-key", "model": "mock-1", "mcp_servers": {},
    }))

    def run_cli(*extra):
        return subprocess.run(
            [sys.executable, "-m", "cliai", *extra],
            cwd=ROOT, env=env, capture_output=True, text=True, timeout=120,
        )

    failures = []

    # 1. key verification + model listing
    r = run_cli("--list-models")
    print("--- --list-models ---")
    print(r.stdout, r.stderr)
    if "mock-1" not in r.stdout or "mock-2" not in r.stdout:
        failures.append("--list-models did not list mock models")

    # 2. python tool call
    r = run_cli("-p", "what is 2+2?")
    print("--- -p (python tool) ---")
    print(r.stdout, r.stderr)
    if "4" not in r.stdout:
        failures.append("python tool result missing from answer")

    # 3. session was saved (--continue target exists)
    sessions = list((Path(home) / "sessions").glob("*.json"))
    print(f"--- sessions saved: {len(sessions)} ---")
    if not sessions:
        failures.append("no session file saved")

    # 4. MCP: real stdio server, model calls its tool
    (Path(home) / "mcp.json").write_text(json.dumps({
        "mcpServers": {"demo": {"command": sys.executable, "args": [str(ROOT / "examples" / "mcp_server.py")]}}
    }))
    r = run_cli("-p", "add 2 and 3 using the mcp tool")
    print("--- -p (MCP tool) ---")
    print(r.stdout, r.stderr)
    if "5" not in r.stdout:
        failures.append("MCP tool result missing from answer")

    server.shutdown()
    if failures:
        print("\nFAILURES:")
        for f in failures:
            print(f"  ✗ {f}")
        return 1
    print("\n✓ all smoke tests passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
