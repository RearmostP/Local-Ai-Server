"""HTTP interface of the agents service.

GET  /status      who exists, root marked
GET  /agents      same list, for callers that ask by that name
POST /checkpoint  save every agent's memory now

Chat through an agent comes next, once the model manager exposes
the brain. Until then this service owns the definitions and the
checkpoint the model manager already asks for.
"""
import json
from urllib.parse import parse_qs, urlparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from chat import chat
from checkpoint import checkpoint_all
from registry import Registry
from sessions import delete_session, list_sessions, read_session


def make_handler(config, registry):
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
            parsed = urlparse(self.path)
            query = parse_qs(parsed.query)
            if parsed.path == "/sessions":
                self.send_json(list_sessions(
                    config, registry, query.get("agent", ["adam"])[0]))
            elif parsed.path == "/session":
                self.send_json(read_session(
                    config, registry, query.get("agent", ["adam"])[0],
                    query.get("session", [""])[0]))
            elif self.path in ("/status", "/agents"):
                self.send_json({"agents": registry.list_agents()})
            else:
                self.send_json({"error": "not found"}, 404)

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            try:
                request = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                request = {}

            if self.path == "/session/delete":
                self.send_json(delete_session(
                    config, registry,
                    request.get("agent", "adam"),
                    request.get("session", "")))
            elif self.path == "/checkpoint":
                self.send_json({"checkpoint": checkpoint_all(registry)})
            elif self.path == "/chat":
                self.send_json(chat(
                    config, registry,
                    request.get("agent", "adam"),
                    request.get("session", "default"),
                    request.get("text", ""),
                    root=bool(request.get("root", False)),
                    attachment=request.get("attachment")))
            else:
                self.send_json({"error": "not found"}, 404)

    return Handler


def serve(config):
    registry = Registry(config)
    port = config.get("port", 18111)
    print(f"agents on {port}: {', '.join(registry.definitions)}", flush=True)
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(config, registry))
    server.serve_forever()
