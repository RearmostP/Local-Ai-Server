"""HTTP interface of the web service.

GET  /               index.html, the final minimal interface
GET  /css/* /js/*    interface files, split by topic
GET  /api/agents     agent list, from the agents service
POST /api/chat       {agent, session, text, root, attachment,
                      request_id} -> reply
POST /api/chat/stop  {agent, session, request_id} -> stop that turn
GET  /api/sessions   chat history list (?q= searches title+content)
GET  /api/session    messages of one session
GET  /api/memory     hardware memory scan, from the model manager
GET  /api/status     engine states, from the model manager
POST /api/engine/start|stop  {engine} -> model manager
POST /api/engine/emergency-unload  {} -> unload everything
POST /api/session/delete     {agent, session} -> agents service
POST /api/session/rename     {agent, session, title} -> agents service
POST /api/agents/create      {id, name, personality, root_capable,
                              tool_profile, read_scope, template?}
GET  /api/agents/templates   personality templates
GET  /api/agents/detail      ?agent= personality + memory
POST /api/agents/update      edit name/personality/memory/permissions
POST /api/agents/delete      {id} (not default/last)
POST /api/memory/propose     {agent, session} summary, writes nothing
POST /api/memory/approve     {agent, session, proposal} David approves
POST /api/context/reset      {agent, session, reason} clear model memory

Security:
- Static: only index.html at the root, plus whitelisted extensions
  under css/ and js/, resolved with realpath inside that subdir.
  config/src/docs/backups/old pages are never served, `..` included.
- POST /api/* requires Content-Type application/json and a valid
  X-CSRF-Token (injected into index.html same-origin). A cross-site
  simple POST can set neither, so CSRF is blocked with 403.
- Body cap 5MB, socket timeout on the connection.
- Cache: css/js get a short max-age; index (CSRF injection) and
  API responses are no-store. The access log carries method,
  path without query string, and status code.

The hardware monitor is a private function of this interface,
with no process of its own.
"""
import hmac
import html
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

from config import read_csrf_token
from proxy import (agent_chat, agent_chat_stop, agent_create,
                   agent_delete, agent_detail, agent_templates,
                   agent_update,
                   agent_session, context_reset, memory_approve,
                   memory_propose,
                   agent_session_delete,
                   agent_session_rename,
                   agent_sessions, agents_status, engine_emergency_unload,
                   engine_start, engine_stop, model_memory, model_status)

STATIC_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
}
STATIC_SUBDIRS = ("css", "js")
CSRF_PLACEHOLDER = "__CSRF_TOKEN__"
MAX_BODY = 5 * 1024 * 1024


def resolve_static_path(static_dir, url_path):
    """Real path of a servable static file, or None.

    Only / and /index.html at the root; everything else must live
    under css/ or js/ (after realpath, so `..` and symlinks that
    escape the subdir are rejected) with a whitelisted extension.
    """
    path = unquote(url_path or "")
    if "\x00" in path or "\\" in path:
        return None
    base = os.path.realpath(static_dir)
    if path in ("/", "/index.html"):
        candidate = os.path.join(base, "index.html")
        return candidate if os.path.isfile(candidate) else None
    parts = [p for p in path.split("/") if p not in ("", ".")]
    if len(parts) < 2 or parts[0] not in STATIC_SUBDIRS:
        return None
    if os.path.splitext(parts[-1])[1].lower() not in STATIC_TYPES:
        return None
    subdir = os.path.realpath(os.path.join(base, parts[0]))
    candidate = os.path.realpath(os.path.join(base, *parts))
    if candidate != subdir and not candidate.startswith(subdir + os.sep):
        return None
    return candidate if os.path.isfile(candidate) else None


def make_handler(config):
    class Handler(BaseHTTPRequestHandler):
        # Per-operation socket timeout: a stalled client cannot hold
        # a thread forever. Long upstream waits (chat/engine start)
        # do no socket I/O on this connection meanwhile.
        timeout = 60

        def log_message(self, format, *args):
            # Called by log_request with (requestline, status, size).
            # Log method, path without the query string (search text
            # stays out of the log), and the status code.
            status = args[1] if len(args) > 1 else "-"
            path = urlparse(self.path or "").path or "-"
            print(f"web {self.command or '-'} {path} {status}",
                  flush=True)

        def log_error(self, format, *args):
            # send_error also calls send_response, which logs the
            # status line above; the raw requestline (with query)
            # is not logged separately.
            pass

        def send_json(self, obj, code=200):
            body = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def send_static(self, url_path):
            path = resolve_static_path(config["static_dir"], url_path)
            if path is None:
                self.send_json({"error": "not found"}, 404)
                return
            try:
                with open(path, "rb") as f:
                    body = f.read()
            except OSError:
                self.send_json({"error": "not found"}, 404)
                return
            if os.path.basename(path) == "index.html":
                # Same-origin CSRF token for js/api.js. Internal/root
                # tokens are never injected anywhere.
                token = html.escape(read_csrf_token(config),
                                    quote=True)
                body = body.replace(CSRF_PLACEHOLDER.encode(),
                                    token.encode())
            ext = os.path.splitext(path)[1].lower()
            self.send_response(200)
            self.send_header("Content-Type", STATIC_TYPES[ext])
            self.send_header("Content-Length", str(len(body)))
            # css/js are plain files: short cache saves re-reads on
            # reload, short enough that a deploy shows up quickly.
            # index carries the injected CSRF token: never cached.
            # API JSON is no-store in send_json.
            if ext in (".css", ".js"):
                self.send_header("Cache-Control",
                                 "private, max-age=60")
            else:
                self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def csrf_valid(self):
            expected = read_csrf_token(config)
            sent = self.headers.get("X-CSRF-Token") or ""
            return bool(expected) and hmac.compare_digest(sent, expected)

        def do_GET(self):
            parsed = urlparse(self.path)
            path = parsed.path
            query = parse_qs(parsed.query)
            if path == "/api/sessions":
                code, obj = agent_sessions(config, query.get("agent", [""])[0],
                                       query.get("q", [""])[0])
                self.send_json(obj, code)
            elif path == "/api/session":
                code, obj = agent_session(config, query.get("agent", [""])[0],
                                          query.get("session", [""])[0])
                self.send_json(obj, code)
            elif path == "/api/agents":
                code, obj = agents_status(config)
                self.send_json(obj, code)
            elif path == "/api/agents/templates":
                code, obj = agent_templates(config)
                self.send_json(obj, code)
            elif path == "/api/agents/detail":
                code, obj = agent_detail(
                    config, query.get("agent", [""])[0])
                self.send_json(obj, code)
            elif path == "/api/memory":
                code, obj = model_memory(config)
                self.send_json(obj, code)
            elif path == "/api/status":
                code, obj = model_status(config)
                self.send_json(obj, code)
            elif path.startswith("/api/"):
                self.send_json({"error": "not found"}, 404)
            else:
                self.send_static(path)

        def do_POST(self):
            path = urlparse(self.path).path
            if not path.startswith("/api/"):
                self.send_json({"error": "not found"}, 404)
                return
            content_type = (self.headers.get("Content-Type") or "")
            content_type = content_type.split(";")[0].strip().lower()
            if content_type != "application/json" or not self.csrf_valid():
                self.send_json({"error": "forbidden"}, 403)
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except (TypeError, ValueError):
                self.send_json({"error": "bad content-length"}, 400)
                return
            if length < 0:
                self.send_json({"error": "bad content-length"}, 400)
                return
            if length > MAX_BODY:
                self.send_json({"error": "body too large"}, 413)
                return
            try:
                request = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                self.send_json({"error": "bad json"}, 400)
                return
            if not isinstance(request, dict):
                self.send_json({"error": "bad json"}, 400)
                return
            if path == "/api/agents/create":
                code, obj = agent_create(config, request)
                self.send_json(obj, code)
            elif path == "/api/agents/update":
                code, obj = agent_update(config, request)
                self.send_json(obj, code)
            elif path == "/api/agents/delete":
                code, obj = agent_delete(config, request)
                self.send_json(obj, code)
            elif path == "/api/memory/propose":
                code, obj = memory_propose(config, request)
                self.send_json(obj, code)
            elif path == "/api/memory/approve":
                code, obj = memory_approve(config, request)
                self.send_json(obj, code)
            elif path == "/api/context/reset":
                code, obj = context_reset(config, request)
                self.send_json(obj, code)
            elif path == "/api/session/rename":
                code, obj = agent_session_rename(config, request)
                self.send_json(obj, code)
            elif path == "/api/session/delete":
                code, obj = agent_session_delete(config, request)
                self.send_json(obj, code)
            elif path == "/api/chat/stop":
                code, obj = agent_chat_stop(config, request)
                self.send_json(obj, code)
            elif path == "/api/chat":
                # CSRF already validated above; only now may the proxy
                # attach the root token for a root chat.
                code, obj = agent_chat(config, request, csrf_valid=True)
                self.send_json(obj, code)
            elif path == "/api/engine/start":
                code, obj = engine_start(config, request)
                self.send_json(obj, code)
            elif path == "/api/engine/stop":
                code, obj = engine_stop(config, request)
                self.send_json(obj, code)
            elif path == "/api/engine/emergency-unload":
                code, obj = engine_emergency_unload(config)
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
