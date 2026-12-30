"""HTTP interface of the tools service.

GET  /status   tools, allowed dirs, levels
GET  /tools    definitions for the brain
POST /call     {"agent", "session", "root", "tool", "arguments"}
               -> {"ok": true, "result": ...} or {"ok": false, "error": ...}

Every endpoint requires X-Internal-Token matching the internal
token file (see tokens.py). "root": true in the body is only a
request: it is honored only when X-Root-Token also matches the root
token file, otherwise the whole call is denied and logged. A model
or a local process that can reach this port cannot grant itself
root by writing true in JSON.

Every call is logged: who, tool, root, outcome (approved /
rejected / error / root_denied / unauthorized / unknown_tool) and a
result summary. One service, one log, so bugs map to one place.
Results are truncated to the config limit so context cannot explode.

Errors returned to the caller are generic: no server paths, no
allowed-dirs list, no internal URLs. The detailed exception is
written to the server log only. Rejected and ToolError messages
are the exception: tools write those for the caller, so they are
kept generic at the raise site.

Request paths are normalized before matching, so /status?x=1,
/status/ and /call?x=1 reach the same handlers as /status and
/call.
"""
import json
import os
import socket
import ssl
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from permissions import (Rejected, ToolError, allowed_dirs,
                         check_level, scoped_config)
from registry import BY_NAME, definitions
from tokens import check_token

LOG_LOCK = threading.Lock()
MAX_BODY_BYTES = 10 * 1024 * 1024
# Concurrent request threads. A long exec holds its thread for up
# to the exec timeout, so unbounded threads are unbounded work;
# past the cap, connections wait in the listen backlog instead.
MAX_THREADS = 32

# One open append handle for the call log, reopened when the
# path changes or the file was rotated/replaced under us.
_LOG_HANDLE = None
_LOG_PATH = None


def _log_handle(path):
    """Open append handle for path. Caller holds LOG_LOCK."""
    global _LOG_HANDLE, _LOG_PATH
    if _LOG_HANDLE is not None and _LOG_PATH == path:
        try:
            on_disk = os.stat(path)
            opened = os.fstat(_LOG_HANDLE.fileno())
            if (on_disk.st_dev, on_disk.st_ino) == \
                    (opened.st_dev, opened.st_ino):
                return _LOG_HANDLE
        except OSError:
            pass  # rotated away or deleted: reopen below
    if _LOG_HANDLE is not None:
        try:
            _LOG_HANDLE.close()
        except OSError:
            pass
        _LOG_HANDLE = None
        _LOG_PATH = None
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    _LOG_HANDLE = open(path, "a", encoding="utf-8")
    _LOG_PATH = path
    return _LOG_HANDLE


def log_call(config, agent, root, tool_name, outcome, summary):
    path = config.get("log_file")
    if not path:
        return
    if not os.path.isabs(path):
        path = os.path.join(config.get("_service_dir", "."), path)
    entry = {
        "time": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "agent": str(agent)[:100], "root": bool(root),
        "tool": str(tool_name)[:100],
        # approved stays for old log readers; outcome is the truth:
        # a tool that errored was not an approved success.
        "approved": outcome == "approved",
        "outcome": outcome,
        "summary": str(summary)[:300],
    }
    line = json.dumps(entry, ensure_ascii=False) + "\n"
    with LOG_LOCK:
        handle = _log_handle(path)
        handle.write(line)
        handle.flush()


def _client_error(error):
    """Generic caller-facing text for an unexpected exception.

    The brain still learns the kind of failure (not found,
    permission, timeout) so it can react, but never a server
    path, an internal URL or an OS message. Detail is logged.
    """
    if isinstance(error, FileNotFoundError):
        return "file or directory not found"
    if isinstance(error, PermissionError):
        return "permission denied"
    if isinstance(error, IsADirectoryError):
        return "path is a directory"
    if isinstance(error, NotADirectoryError):
        return "path is not a directory"
    if isinstance(error, UnicodeDecodeError):
        return "file is not valid UTF-8 text"
    if isinstance(error, socket.gaierror):
        return "cannot resolve the host"
    if isinstance(error, ssl.SSLError):
        return "TLS connection failed"
    if isinstance(error, (TimeoutError, socket.timeout)):
        return "operation timed out"
    if isinstance(error, ConnectionError):
        return "network connection failed"
    if isinstance(error, KeyError) and error.args:
        return f"missing required argument: {error.args[0]}"
    if isinstance(error, (TypeError, ValueError)):
        return "invalid argument"
    return "tool failed"


def call_tool(config, agent, root, tool_name, arguments, session=""):
    tool = BY_NAME.get(tool_name)
    if not tool:
        log_call(config, agent, root, tool_name,
                 "unknown_tool", "unknown tool")
        return {"ok": False, "error": "unknown tool"}
    scoped, error = scoped_config(config, agent, session, bool(root))
    if error:
        log_call(config, agent, root, tool_name, "rejected", error)
        return {"ok": False, "error": f"rejected: {error}"}
    try:
        check_level(scoped, tool_name, root)
        result = tool["execute"](scoped, bool(root), arguments or {})
    except Rejected as error:
        log_call(config, agent, root, tool_name, "rejected",
                 f"{type(error).__name__}: {error}")
        return {"ok": False, "error": f"rejected: {error}"}
    except ToolError as error:
        log_call(config, agent, root, tool_name, "error",
                 f"{type(error).__name__}: {error}")
        return {"ok": False, "error": f"tool error: {error}"}
    except Exception as error:
        # Detail stays in the server log; the caller gets the
        # generic kind only.
        log_call(config, agent, root, tool_name, "error",
                 f"{type(error).__name__}: {error}")
        return {"ok": False,
                "error": f"tool error: {_client_error(error)}"}
    limit = int(config.get("result_limit_chars", 14000))
    text = str(result)
    if len(text) > limit:
        text = text[:limit] + f"\n... (truncated at {limit} chars)"
    log_call(config, agent, root, tool_name, "approved", text[:200])
    return {"ok": True, "result": text}


def normalized_path(raw_path):
    """Request path without query/fragment or trailing slash.

    /status?x=1, /status/ and //status all mean /status; the
    root path stays /. Matching stays exact after this, so no
    new route appears by accident.
    """
    path = raw_path.split("?", 1)[0].split("#", 1)[0]
    while "//" in path:
        path = path.replace("//", "/")
    if len(path) > 1:
        path = path.rstrip("/")
    return path or "/"


def make_handler(config):
    class Handler(BaseHTTPRequestHandler):
        # Socket inactivity timeout for reading the request; a long
        # exec happens after the body is read.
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
                log_call(config, "unknown", False, "",
                         "unauthorized", "internal token not configured")
                self.send_json(
                    {"error": "internal token not configured"}, 503)
                return False
            if not result:
                self.close_connection = True
                log_call(config, "unknown", False, "",
                         "unauthorized", "bad or missing internal token")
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
                path = normalized_path(self.path)
                if path == "/status":
                    self.send_json({
                        "tools": list(BY_NAME),
                        "allowed_dirs": allowed_dirs(config),
                        "tool_levels": config.get("tool_levels", {}),
                        "result_limit_chars":
                            config.get("result_limit_chars"),
                    })
                elif path == "/tools":
                    self.send_json({"tools": definitions(config)})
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
                if normalized_path(self.path) != "/call":
                    self.send_json({"error": "not found"}, 404)
                    return
                arguments = request.get("arguments", {})
                if not isinstance(arguments, dict):
                    self.send_json(
                        {"ok": False,
                         "error": "arguments must be an object"}, 400)
                    return
                agent = request.get("agent", "unknown")
                tool_name = request.get("tool", "")
                root = bool(request.get("root", False))
                if root:
                    # The body asks, the header decides.
                    root_check = check_token(
                        config, "root_token_file",
                        self.headers.get("X-Root-Token"))
                    if root_check is not True:
                        log_call(
                            config, agent, True, tool_name, "root_denied",
                            "root requested without a valid root token"
                            if root_check is False else
                            "root requested but no root token configured")
                        self.send_json(
                            {"ok": False,
                             "error": "root requires a valid "
                                      "X-Root-Token"}, 403)
                        return
                self.send_json(call_tool(
                    config, agent, root, tool_name, arguments,
                    session=request.get("session", "")))
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as error:
                self._send_error(error)

        def _send_error(self, error):
            # Detail to the server log, generic text to the caller.
            print(f"internal error: {type(error).__name__}: {error}",
                  file=sys.stderr, flush=True)
            try:
                self.send_json({"error": "internal error"}, 500)
            except Exception:
                pass

    return Handler


def validate_tool_levels(config):
    """Every known tool needs a level; no level may name a typo.

    config.py already checked each level value against the
    whitelist. Here the registry is known, so a misspelled tool
    name or a missing level stops startup instead of leaving a
    tool silently unconfigured. To disable a tool, set its level
    to "disabled": check_level then refuses every call, root
    included, and /tools stops advertising it. ("root" does not
    disable a tool; it only requires the root token.)
    """
    levels = config.get("tool_levels", {})
    unknown = sorted(set(levels) - set(BY_NAME))
    missing = sorted(set(BY_NAME) - set(levels))
    if unknown or missing:
        raise ValueError(
            "config tool_levels does not match the tools: "
            f"unknown={unknown} missing={missing}")


class BoundedThreadingHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer with a cap on concurrent threads.

    process_request runs in the serve loop: acquiring a slot
    there means extra connections wait in the listen backlog
    instead of spawning unbounded threads (each possibly a
    minutes-long exec).
    """

    daemon_threads = True
    request_queue_size = 64

    def __init__(self, *args, max_threads=MAX_THREADS, **kwargs):
        self._thread_slots = threading.BoundedSemaphore(max_threads)
        super().__init__(*args, **kwargs)

    def process_request(self, request, client_address):
        self._thread_slots.acquire()
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._thread_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._thread_slots.release()


def serve(config):
    validate_tool_levels(config)
    port = config.get("port", 18113)
    print(f"tools on {port}: {', '.join(BY_NAME)}", flush=True)
    print(f"allowed dirs: {allowed_dirs(config)}", flush=True)
    if not config.get("exec_sandbox", True):
        # Loud at startup, whichever way it resolves per call
        # (see shell.py): refused without the ack, direct and
        # warned per call with it. Never a silent boundary drop.
        if config.get("exec_unsandboxed_ack", False) is True:
            print("WARNING: exec_sandbox=false with "
                  "exec_unsandboxed_ack=true: non-root exec runs "
                  "direct, UNSANDBOXED, with only the working-dir "
                  "check", file=sys.stderr, flush=True)
        else:
            print("WARNING: exec_sandbox=false without "
                  "exec_unsandboxed_ack=true: non-root exec will "
                  "be refused (fail closed)",
                  file=sys.stderr, flush=True)
    server = BoundedThreadingHTTPServer(
        ("127.0.0.1", port), make_handler(config))
    server.serve_forever()
