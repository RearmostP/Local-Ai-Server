"""HTTP interface of the tools service.

GET  /status   tools, allowed dirs, levels
GET  /tools    definitions for the brain
POST /call     {"agent", "root", "tool", "arguments"}
               -> {"ok": true, "result": ...} or {"ok": false, "error": ...}

Every call is logged: who, tool, root, approved or rejected, and a
result summary. One service, one log, so bugs map to one place.
Results are truncated to the config limit so context cannot explode.
"""
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from permissions import Rejected, allowed_dirs, check_level
from registry import BY_NAME, definitions

LOG_LOCK = threading.Lock()


def log_call(config, agent, root, tool_name, approved, summary):
    path = config.get("log_file")
    if not path:
        return
    if not os.path.isabs(path):
        path = os.path.join(config["_service_dir"], path)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    entry = {
        "time": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "agent": agent, "root": bool(root), "tool": tool_name,
        "approved": approved, "summary": str(summary)[:300],
    }
    with LOG_LOCK:
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def call_tool(config, agent, root, tool_name, arguments):
    tool = BY_NAME.get(tool_name)
    if not tool:
        log_call(config, agent, root, tool_name, False, "unknown tool")
        return {"ok": False, "error": f"unknown tool: {tool_name}"}
    try:
        check_level(config, tool_name, root)
        result = tool["execute"](config, bool(root), arguments or {})
    except Rejected as error:
        log_call(config, agent, root, tool_name, False, error)
        return {"ok": False, "error": f"rejected: {error}"}
    except Exception as error:
        log_call(config, agent, root, tool_name, True, f"error: {error}")
        return {"ok": False, "error": f"tool error: {error}"}
    limit = int(config.get("result_limit_chars", 14000))
    text = str(result)
    if len(text) > limit:
        text = text[:limit] + f"\n... (truncated at {limit} chars)"
    log_call(config, agent, root, tool_name, True, text[:200])
    return {"ok": True, "result": text}


def make_handler(config):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send_json(self, obj, code=200):
            body = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/status":
                self.send_json({
                    "tools": list(BY_NAME),
                    "allowed_dirs": allowed_dirs(config),
                    "tool_levels": config.get("tool_levels", {}),
                    "result_limit_chars": config.get("result_limit_chars"),
                })
            elif self.path == "/tools":
                self.send_json({"tools": definitions()})
            else:
                self.send_json({"error": "not found"}, 404)

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            try:
                request = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                request = {}
            if self.path == "/call":
                self.send_json(call_tool(
                    config,
                    request.get("agent", "unknown"),
                    bool(request.get("root", False)),
                    request.get("tool", ""),
                    request.get("arguments", {})))
            else:
                self.send_json({"error": "not found"}, 404)

    return Handler


def serve(config):
    port = config.get("port", 18113)
    print(f"tools on {port}: {', '.join(BY_NAME)}", flush=True)
    print(f"allowed dirs: {allowed_dirs(config)}", flush=True)
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(config))
    server.serve_forever()
