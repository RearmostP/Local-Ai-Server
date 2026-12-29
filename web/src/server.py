"""HTTP interface of the web service.

GET  /               chat.html
GET  /chat.html      approved chat screen
GET  /settings.html  approved settings screen
GET  /api/agents     agent list, from the agents service
POST /api/chat       {agent, session, text, root} -> agent reply
GET  /api/memory     hardware memory scan, from the model manager
GET  /api/status     engine states, from the model manager

The hardware monitor is a private function of this interface,
with no process of its own.
"""
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from proxy import agent_chat, agents_status, model_memory, model_status

STATIC_FILES = {
    "/": "chat.html",
    "/chat.html": "chat.html",
    "/settings.html": "settings.html",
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
            path = os.path.join(config["static_dir"], filename)
            try:
                with open(path, "rb") as f:
                    body = f.read()
            except OSError:
                self.send_json({"error": "not found"}, 404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = urlparse(self.path).path
            if path in STATIC_FILES:
                self.send_static(STATIC_FILES[path])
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
            if path == "/api/chat":
                code, obj = agent_chat(config, request)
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
