"""HTTP interface of the model manager.

GET  /status   engine states
GET  /memory   memory scan
POST /start    {"engine": "basalt"}  engine on, no model;
               with "model": also load that model explicitly
POST /unload   {"engine": "basalt"}  drop model, engine stays on
POST /stop     {"engine": "basalt"}  engine off
POST /emergency-unload  {}  stop every engine, free VRAM/RAM
POST /chat     {"messages": [...], "model": ..., "tools": [...], "temperature": 0..2 optional,
                "request_id": "...", "timeout_seconds": 600}
POST /chat/cancel {"request_id": "..."}  stop that generation
POST /context/reset {"reason": "..."}  clear model memory

Every endpoint, GET included, requires the X-Internal-Token header
matching the internal token file (see tokens.py). The web proxy and
the agents service send it; a browser page or a random local process
cannot, which is the point. POST also requires
Content-Type: application/json, so a simple cross-origin form/fetch
POST (text/plain) is refused before the body is even read.
"""
import json
import sys
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from brain import cancel_chat, chat_stream, reset_context
from brain import chat as brain_chat
from cancellation import valid_request_id
from engines import Engines
from memory import scan_memory
from tokens import check_token

MAX_BODY_BYTES = 10 * 1024 * 1024


def normalize_path(raw_path):
    """Route path: query/fragment stripped, trailing slash ignored.

    "/status?x=1" and "/status/" are "/status". Nothing else is
    rewritten: "/../status" and encoded forms stay as-is and
    simply do not match a route (404), so normalization cannot
    be used for traversal. (BaseHTTPRequestHandler itself
    collapses a leading "//" to "/" before we see the path.)
    """
    # Manual split, not urlsplit: "//status" would parse as a
    # netloc there.
    path = raw_path.split("?", 1)[0].split("#", 1)[0]
    if len(path) > 1:
        path = path.rstrip("/")
    return path or "/"


def make_handler(engines, config):
    class Handler(BaseHTTPRequestHandler):
        # Socket inactivity timeout for reading the request. Long
        # engine loads happen after the body is read, so this does
        # not cut a slow /start or /chat response.
        timeout = 30

        def log_message(self, *args):
            pass

        def send_json(self, obj, code=200):
            body = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def authorized(self):
            """True, or sends 401/503 and returns False. Fail closed:
            no token file on the server means nobody gets in."""
            result = check_token(
                config, "internal_token_file",
                self.headers.get("X-Internal-Token"))
            if result is None:
                self.close_connection = True
                self.send_json(
                    {"error": "internal token not configured"}, 503)
                return False
            if not result:
                self.close_connection = True
                self.send_json({"error": "unauthorized"}, 401)
                return False
            return True

        def read_json_body(self):
            """Parsed JSON object, or None after sending the error."""
            content_type = (self.headers.get("Content-Type") or "")
            if content_type.split(";")[0].strip().lower() \
                    != "application/json":
                self.close_connection = True
                self.send_json(
                    {"error": "Content-Type must be application/json"},
                    415)
                return None
            if self.headers.get("Transfer-Encoding"):
                self.close_connection = True
                self.send_json(
                    {"error": "chunked bodies are not supported"}, 400)
                return None
            raw_length = self.headers.get("Content-Length")
            try:
                length = int(raw_length) if raw_length is not None else 0
            except ValueError:
                self.close_connection = True
                self.send_json({"error": "bad Content-Length"}, 400)
                return None
            if length < 0:
                self.close_connection = True
                self.send_json({"error": "bad Content-Length"}, 400)
                return None
            if length > MAX_BODY_BYTES:
                self.close_connection = True
                self.send_json({"error": "body too large"}, 413)
                return None
            try:
                request = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                self.send_json({"error": "body is not valid JSON"}, 400)
                return None
            if not isinstance(request, dict):
                self.send_json({"error": "body must be a JSON object"}, 400)
                return None
            return request

        def do_GET(self):
            try:
                if not self.authorized():
                    return
                path = normalize_path(self.path)
                if path == "/status":
                    self.send_json(engines.status())
                elif path == "/memory":
                    self.send_json(scan_memory(engines.states_only()))
                else:
                    self.send_json({"error": "not found"}, 404)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as error:
                self._send_error(error)

        def do_POST(self):
            try:
                if not self.authorized():
                    return
                request = self.read_json_body()
                if request is None:
                    return
                path = normalize_path(self.path)

                if path == "/chat":
                    messages = request.get("messages", [])
                    if not isinstance(messages, list):
                        self.send_json(
                            {"error": "messages must be a list"}, 400)
                        return
                    if request.get("tools") is not None and not \
                            isinstance(request.get("tools"), list):
                        self.send_json(
                            {"error": "tools must be a list"}, 400)
                        return
                    if request.get("model") is not None and not \
                            isinstance(request.get("model"), str):
                        self.send_json(
                            {"error": "model must be a string"}, 400)
                        return
                    request_id = request.get("request_id")
                    if request_id is not None and not \
                            valid_request_id(request_id):
                        self.send_json(
                            {"error": "invalid request_id"}, 400)
                        return
                    temperature = request.get("temperature")
                    if temperature is not None and (
                            not isinstance(temperature, (int, float))
                            or isinstance(temperature, bool)
                            or not 0 <= temperature <= 2):
                        self.send_json(
                            {"error": "temperature must be a number "
                                      "between 0 and 2"}, 400)
                        return
                    timeout = request.get("timeout_seconds", 300)
                    if not isinstance(timeout, (int, float)) or \
                            isinstance(timeout, bool):
                        self.send_json(
                            {"error": "timeout_seconds must be a number"},
                            400)
                        return
                    # The agents deadline caps this already; the
                    # clamp only keeps a direct caller honest.
                    timeout = min(900, max(1, float(timeout)))
                    if request.get("stream"):
                        self._chat_stream(request, messages, timeout)
                        return
                    result = brain_chat(
                        engines, messages, request.get("model"),
                        tools=request.get("tools"),
                        request_id=request_id, timeout=timeout,
                        temperature=request.get("temperature"))
                    # A brain failure is an upstream failure, not a
                    # successful empty answer. A user stop is a
                    # clear stopped state, not a failure.
                    code = result.pop("http_status", None)
                    if code is None:
                        code = 200 if result.get("cancelled") else \
                            (502 if result.get("error") else 200)
                    self.send_json(result, code)
                    return

                if path == "/chat/cancel":
                    request_id = request.get("request_id")
                    if not valid_request_id(request_id):
                        self.send_json(
                            {"error": "invalid request_id"}, 400)
                        return
                    active, recorded = cancel_chat(request_id)
                    self.send_json({"cancelled": recorded,
                                    "active": active,
                                    "request_id": request_id})
                    return

                if path == "/context/reset":
                    self.send_json(reset_context(
                        engines, request.get("reason", "manual")))
                    return

                if path == "/emergency-unload":
                    result = engines.emergency_unload()
                    reset_context(engines, "engine")
                    self.send_json(result, 200 if result["ok"] else 502)
                    return

                engine = request.get("engine")
                if path in ("/start", "/stop", "/unload"):
                    if not isinstance(engine, str) or \
                            engine not in engines.definitions:
                        self.send_json({"error": "unknown engine"}, 400)
                        return
                    if request.get("model") is not None and not \
                            isinstance(request.get("model"), str):
                        self.send_json(
                            {"error": "model must be a string"}, 400)
                        return
                    if path == "/start":
                        result = engines.start(
                            engine, request.get("model"))
                    elif path == "/unload":
                        result = engines.unload_model(engine)
                    else:
                        # No operation lock: stop must interrupt a load.
                        result = engines.stop(engine)
                    # Engine transition clears model memory.
                    reset_context(engines, "engine")
                    self.send_json(result)
                else:
                    self.send_json({"error": "not found"}, 404)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as error:
                self._send_error(error)

        def _chat_stream(self, request, messages, timeout):
            """POST /chat with stream: true — SSE, one event per token.

            delta events carry content pieces as the engine emits
            them; a final done event carries the assembled result
            (content, message with tool_calls, or cancelled/error
            with the partial content). Always HTTP 200 once the
            stream opens: failures travel inside the done event,
            which is also what the Android tsnet bridge can carry.
            """
            self.close_connection = True
            self.send_response(200)
            self.send_header("Content-Type",
                             "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()

            def emit(event):
                line = ("data: " + json.dumps(
                    event, ensure_ascii=False) + "\n\n").encode()
                self.wfile.write(line)
                self.wfile.flush()

            try:
                result = chat_stream(
                    engines, messages, request.get("model"),
                    tools=request.get("tools"),
                    request_id=request.get("request_id"),
                    timeout=timeout, emit=emit,
                    temperature=request.get("temperature"))
                result.pop("http_status", None)
                emit({"type": "done", "result": result})
            except (BrokenPipeError, ConnectionResetError):
                pass

        def _send_error(self, error):
            # Full detail to the private server log; the client
            # gets a generic message with no paths or URLs.
            traceback.print_exception(
                type(error), error, error.__traceback__,
                file=sys.stderr)
            try:
                self.send_json({"error": "internal error"}, 500)
            except Exception:
                pass

    return Handler


def serve(config):
    engines = Engines(config)
    port = config.get("port", 18110)
    print(f"model-manager on {port}", flush=True)
    server = ThreadingHTTPServer(
        ("127.0.0.1", port), make_handler(engines, config))
    server.serve_forever()
