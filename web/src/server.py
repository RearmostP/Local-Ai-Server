"""HTTP interface of the web service.

GET  /               index.html, the final minimal interface
GET  /css/* /js/*    interface files, split by topic
GET  /api/agents     agent list, from the agents service
POST /api/chat       {agent, session, text, root, attachment} -> reply
GET  /api/sessions   chat history list for an agent
GET  /api/session    messages of one session
GET  /api/memory     hardware memory scan, from the model manager
GET  /api/status     engine states, from the model manager
POST /api/engine/start|stop  {engine} -> model manager

The hardware monitor is a private function of this interface,
with no process of its own.
"""
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from proxy import (agent_chat, agent_session, agent_session_delete,
                   agent_sessions, agents_status, engine_start, engine_stop,
                   model_memory, model_status)

STATIC_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
}


def make_handler(config):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            print(f"web {self.command} {self.path}", flush=True)

        def send_json(self, obj, code=200):
            body = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def send_static(self, filename):
            # Only interface files, never outside the static dir.
            base = os.path.normpath(config["static_dir"])
            path = os.path.normpath(os.path.join(base, filename))
            if not path.startswith(base + os.sep):
                self.send_json({"error": "not found"}, 404)
                return
            try:
                with open(path, "rb") as f:
                    body = f.read()
            except OSError:
                self.send_json({"error": "not found"}, 404)
                return
            self.send_response(200)
            self.send_header("Content-Type",
                             STATIC_TYPES.get(os.path.splitext(path)[1],
                                              "application/octet-stream"))
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            parsed = urlparse(self.path)
            path = parsed.path
            query = parse_qs(parsed.query)
            if path == "/":
                self.send_static("index.html")
            elif path.startswith(("/css/", "/js/")) or path == "/index.html":
                self.send_static(path.lstrip("/"))
            elif path == "/api/sessions":
                code, obj = agent_sessions(config, query.get("agent", ["adam"])[0])
                self.send_json(obj, code)
            elif path == "/api/session":
                code, obj = agent_session(config, query.get("agent", ["adam"])[0],
                                          query.get("session", [""])[0])
                self.send_json(obj, code)
            elif path == "/api/agents":
                code, obj = agents_status(config)
                self.send_json(obj, code)
            elif path == "/api/memory":
                code, obj = model_memory(config)
                self.send_json(obj, code)
            elif path == "/api/status":
                code, obj = model_status(config)
                self.send_json(obj, code)
            else:
                self.send_json({"error": "not found"}, 404)

        def do_POST(self):
            path = urlparse(self.path).path
            length = int(self.headers.get("Content-Length") or 0)
            try:
                request = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                request = {}
            if path == "/api/session/delete":
                code, obj = agent_session_delete(config, request)
                self.send_json(obj, code)
            elif path == "/api/chat":
                code, obj = agent_chat(config, request)
                self.send_json(obj, code)
            elif path == "/api/engine/start":
                code, obj = engine_start(config, request)
                self.send_json(obj, code)
            elif path == "/api/engine/stop":
                code, obj = engine_stop(config, request)
                self.send_json(obj, code)
            else:
                self.send_json({"error": "not found"}, 404)

    return Handler


def serve(config):
    port = config.get("port", 18112)
    print(f"web on {port}, agents {config['agents_url']}, "
          f"model-manager {config['model_manager_url']}", flush=True)
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(config))
    server.serve_forever()
