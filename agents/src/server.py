"""HTTP interface of the agents service.

GET  /status      who exists, root marked
GET  /agents      same list, for callers that ask by that name
POST /checkpoint  save every agent's memory now

Chat through an agent comes next, once the model manager exposes
the brain. Until then this service owns the definitions and the
checkpoint the model manager already asks for.
"""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from checkpoint import checkpoint_all
from registry import Registry


def make_handler(registry):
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
            if self.path in ("/status", "/agents"):
                self.send_json({"agents": registry.list_agents()})
            else:
                self.send_json({"error": "not found"}, 404)

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)

            if self.path == "/checkpoint":
                self.send_json({"checkpoint": checkpoint_all(registry)})
            else:
                self.send_json({"error": "not found"}, 404)

    return Handler


def serve(config):
    registry = Registry(config)
    port = config.get("port", 18111)
    print(f"agents on {port}: {', '.join(registry.definitions)}", flush=True)
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(registry))
    server.serve_forever()
