"""HTTP interface of the model manager.

GET  /status   engine states
GET  /memory   memory scan
POST /start    {"engine": "basalt"}
POST /stop     {"engine": "basalt"}
"""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from brain import chat as brain_chat
from engines import Engines
from memory import scan_memory


def make_handler(engines):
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
                self.send_json(engines.status())
            elif self.path == "/memory":
                self.send_json(scan_memory(engines.states_only()))
            else:
                self.send_json({"error": "not found"}, 404)

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            try:
                request = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                request = {}

            if self.path == "/chat":
                self.send_json(brain_chat(
                    engines, request.get("messages", []), request.get("model"),
                    tools=request.get("tools")))
                return

            engine = request.get("engine")
            if engine not in engines.definitions:
                self.send_json({"error": "unknown engine"}, 400)
                return

            if self.path == "/start":
                self.send_json(engines.start(engine))
            elif self.path == "/stop":
                with engines.lock:
                    self.send_json(engines.stop(engine))
            else:
                self.send_json({"error": "not found"}, 404)

    return Handler


def serve(config):
    engines = Engines(config)
    port = config.get("port", 18110)
    print(f"model-manager on {port}", flush=True)
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(engines))
    server.serve_forever()
