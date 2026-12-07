"""MCP server over stdio (newline-delimited JSON-RPC 2.0). Serves the tf_* tools.
Run: python mcp_server.py   (the plugin's .mcp.json starts it)"""
from __future__ import annotations

import json
import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tf import __version__, tools  # noqa: E402

PROTOCOL = "2025-06-18"


def _reply(msg_id, result=None, error=None) -> None:
    out = {"jsonrpc": "2.0", "id": msg_id}
    if error is not None:
        out["error"] = error
    else:
        out["result"] = result
    sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def handle(ctx: tools.Ctx, msg: dict) -> None:
    method, msg_id = msg.get("method"), msg.get("id")
    if method == "initialize":
        ver = (msg.get("params") or {}).get("protocolVersion") or PROTOCOL
        _reply(msg_id, {"protocolVersion": ver, "capabilities": {"tools": {}},
                        "serverInfo": {"name": "task-flow", "version": __version__},
                        "instructions": "Task store and routing of Task-Flow 2.1. Start with tf_status."})
    elif method == "tools/list":
        _reply(msg_id, {"tools": [{"name": n, "description": t["description"], "inputSchema": t["inputSchema"]}
                                  for n, t in tools.TOOLS.items()]})
    elif method == "tools/call":
        p = msg.get("params") or {}
        try:
            res = tools.call(ctx, p.get("name", ""), p.get("arguments") or {})
            text = res if isinstance(res, str) else json.dumps(res, ensure_ascii=False, separators=(",", ":"))
            _reply(msg_id, {"content": [{"type": "text", "text": text}], "isError": False})
        except tools.ToolError as e:
            _reply(msg_id, {"content": [{"type": "text", "text": str(e)}], "isError": True})
        except Exception as e:  # a bug here must not kill the server
            sys.stderr.write(traceback.format_exc())
            _reply(msg_id, {"content": [{"type": "text", "text": f"Internal tool error: {type(e).__name__}: {e}. "
                                                                 f"Do the step by hand and record a lesson (tf_log kind=lesson)."}], "isError": True})
    elif method == "ping":
        _reply(msg_id, {})
    elif msg_id is not None:
        _reply(msg_id, error={"code": -32601, "message": f"Method not found: {method}"})


def main() -> None:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    ctx = tools.Ctx()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if isinstance(msg, dict):
            handle(ctx, msg)


if __name__ == "__main__":
    main()
