"""HTTP interface of the agents service.

GET  /status         who exists, root marked
GET  /agents         same list, for callers that ask by that name
GET  /sessions       session list for an agent
GET  /session        one session's visible messages
POST /chat           chat through an agent, with attachment support
POST /session/delete delete one session
POST /checkpoint     save every agent's memory now

Authentication (token contract, see tokens.py): every endpoint
requires X-Internal-Token; the web proxy sends it for browser
traffic and the model manager sends it for /checkpoint. POST also
requires an application/json body, so a simple cross-site form
POST cannot reach here. "root": true in a chat body is honored
only together with a valid X-Root-Token header; that token, and
only then, is forwarded to the tools service. Missing token files
fail closed: everything is 401.

Bodies are capped at 5MB, which fits a 2MB attachment in base64
plus text, and sockets time out instead of hanging a thread.
Paths are normalized (query string ignored for routing, duplicate
and trailing slashes collapsed), so /status/?x=1 is /status.
Statuses are honest: unknown agent/session 404, bad input 400,
root not capable 403, brain failure 502 (504 on timeout), and any
unexpected exception a generic JSON 500 with the real error only
in the private server log — never the handler's default HTML.
"""
import json
import re
from urllib.parse import parse_qs, urlparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import errors
import tokens
from chat import chat
from checkpoint import checkpoint_all
from registry import Registry
from sessions import delete_session, list_sessions, read_session

MAX_BODY_BYTES = 5 * 1024 * 1024
SOCKET_TIMEOUT = 30  # seconds to receive a request / send a reply


def normalize_path(raw_path):
    """Routing path: no query, no duplicate/trailing slashes."""
    # Split the query off by hand: urlparse would read a leading
    # "//chat" as a network location, not a path.
    path = re.sub(r"/+", "/", (raw_path or "/").split("?")[0]
                  .split("#")[0] or "/")
    if len(path) > 1:
        path = path.rstrip("/")
    return path or "/"


def make_handler(config, registry):
    class Handler(BaseHTTPRequestHandler):
        timeout = SOCKET_TIMEOUT

        def log_message(self, *args):
            pass

        def send_json(self, obj, code=200):
            body = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def send_result(self, result):
            # Service functions carry their HTTP status in the dict;
            # it is transport, not part of the response body.
            if isinstance(result, dict):
                self.send_json(result, result.pop("http_status", 200))
            else:
                self.send_json(result)

        def _internal_error(self, error):
            errors.log_private("agents request failed", error)
            try:
                self.send_json({"error": "internal error"}, 500)
            except Exception:
                pass  # client already gone; nothing more to send

        def _authorized(self):
            return tokens.valid_token(
                self.headers.get("X-Internal-Token"),
                tokens.internal_token(config))

        def do_GET(self):
            try:
                self._get()
            except Exception as error:
                self._internal_error(error)

        def _get(self):
            if not self._authorized():
                self.send_json({"error": "unauthorized"}, 401)
                return
            path = normalize_path(self.path)
            query = parse_qs(urlparse(self.path).query)
            if path == "/sessions":
                self.send_result(list_sessions(
                    config, registry, query.get("agent", ["adam"])[0]))
            elif path == "/session":
                self.send_result(read_session(
                    config, registry, query.get("agent", ["adam"])[0],
                    query.get("session", [""])[0]))
            elif path in ("/status", "/agents"):
                self.send_json({"agents": registry.list_agents()})
            else:
                self.send_json({"error": "not found"}, 404)

        def do_POST(self):
            try:
                self._post()
            except Exception as error:
                self._internal_error(error)

        def _post(self):
            if not self._authorized():
                self.send_json({"error": "unauthorized"}, 401)
                return
            content_type = (self.headers.get("Content-Type") or "")
            if content_type.split(";")[0].strip().lower() != "application/json":
                self.send_json({"error": "expected application/json"}, 415)
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except (TypeError, ValueError):
                self.send_json({"error": "invalid Content-Length"}, 400)
                return
            if length < 0:
                self.send_json({"error": "invalid Content-Length"}, 400)
                return
            if length > MAX_BODY_BYTES:
                self.send_json({"error": "request body too large"}, 413)
                return
            try:
                request = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                self.send_json({"error": "invalid JSON body"}, 400)
                return
            if not isinstance(request, dict):
                self.send_json({"error": "JSON body must be an object"}, 400)
                return

            path = normalize_path(self.path)
            if path == "/session/delete":
                self.send_result(delete_session(
                    config, registry,
                    request.get("agent", "adam"),
                    request.get("session", "")))
            elif path == "/checkpoint":
                results = checkpoint_all(registry)
                code = 200 if all(v == "saved" for v in results.values()) \
                    else 500
                self.send_json({"checkpoint": results}, code)
            elif path == "/chat":
                # Root only with a valid root token; the token is
                # forwarded to tools, never taken from the body.
                provided_root = self.headers.get("X-Root-Token")
                root_authorized = bool(request.get("root", False)) and \
                    tokens.valid_token(provided_root,
                                       tokens.root_token(config))
                result = chat(
                    config, registry,
                    request.get("agent", "adam"),
                    request.get("session", "default"),
                    request.get("text", ""),
                    root=root_authorized,
                    attachment=request.get("attachment"),
                    root_token=provided_root if root_authorized else None)
                self.send_result(result)
            else:
                self.send_json({"error": "not found"}, 404)

    return Handler


def serve(config):
    registry = Registry(config)
    port = config.get("port", 18111)
    print(f"agents on {port}: {', '.join(registry.definitions)}", flush=True)
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(config, registry))
    server.serve_forever()
