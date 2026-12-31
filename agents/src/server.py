"""HTTP interface of the agents service.

GET  /status         who exists, root marked
GET  /agents         same list, for callers that ask by that name
GET  /sessions       session list for an agent (?q= searches title+content)
GET  /session        one session's visible messages
POST /chat           chat through an agent (no_memory: true = test,
                     excluded from automatic memory)
POST /chat/stop      {agent, session, request_id} stop that turn
POST /session/delete delete one session
POST /session/rename {agent, session, title} rename (empty title clears)
POST /checkpoint     save every agent's memory now
POST /agents/create  {id, name, personality, root_capable,
                      tool_profile, read_scope, temperature?, template?} new agent
GET  /agents/detail  ?agent= one agent + personality + memory
GET  /agents/templates  personality templates for creation
POST /agents/update  {id, name, personality, memory?,
                      root_capable, tool_profile, read_scope, temperature?}
POST /agents/delete  {id} delete folder (not default/last)
POST /memory/propose {agent, session} brain summary, writes nothing
POST /memory/approve {agent, session, proposal} append to memory.md
GET  /memory/list    ?agent= automatic vector memories + toggles
POST /memory/add     {agent, text} manual memory
POST /memory/update  {agent, id, text} edit one memory
POST /memory/delete  {agent, id} delete one memory
POST /memory/toggle  {agent?, auto} per-agent or global auto switch
POST /context/reset  {agent, session, reason} clear model memory

Authentication (token contract, see tokens.py): every endpoint
requires X-Internal-Token; the web proxy sends it for browser
traffic and the model manager sends it for /checkpoint. POST also
requires an application/json body, so a simple cross-site form
POST cannot reach here. "root": true in a chat body, and an
always-root agent, both require a valid X-Root-Token header:
without one the chat is refused with 403, never silently run
without root. A validated token is forwarded to the tools
service. Missing token files fail closed: everything is 401.

Requests that name no agent use config["default_agent"] (from
config/system.json, resolved by central_config); no agent id is
hardcoded here.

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
from chat import ask_brain, cancel_chat, chat
from context import reset_context
import memory as memory_lib
import vector_memory
from checkpoint import checkpoint_all
from registry import Registry
from sessions import (delete_session, list_sessions, read_session,
                      rename_session)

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
    default_agent = config.get("default_agent")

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
                    config, registry,
                    (query.get("agent") or [default_agent])[0]
                    or default_agent,
                    query.get("q", [""])[0]))
            elif path == "/session":
                self.send_result(read_session(
                    config, registry,
                    (query.get("agent") or [default_agent])[0]
                    or default_agent,
                    query.get("session", [""])[0]))
            elif path in ("/status", "/agents"):
                self.send_json({"agents": registry.list_agents()})
            elif path == "/agents/templates":
                self.send_json({"templates": registry.templates()})
            elif path == "/memory/list":
                definition = registry.get(
                    query.get("agent", [default_agent])[0]
                    or default_agent)
                if not definition:
                    self.send_json({"error": "unknown agent"}, 404)
                else:
                    self.send_json(vector_memory.list_memories(
                        config, definition))
            elif path == "/agents/detail":
                detail, error = registry.detail(
                    query.get("agent", [""])[0])
                if error:
                    self.send_json({"error": error[0]}, error[1])
                else:
                    self.send_json({"agent": detail})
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
            if path == "/session/rename":
                self.send_result(rename_session(
                    config, registry,
                    request.get("agent") or default_agent,
                    request.get("session", ""),
                    request.get("title", "")))
            elif path == "/session/delete":
                self.send_result(delete_session(
                    config, registry,
                    request.get("agent") or default_agent,
                    request.get("session", "")))
            elif path == "/agents/create":
                definition, error = registry.create(
                    request.get("id", ""), request.get("name", ""),
                    request.get("personality", ""),
                    request.get("root_capable", False),
                    request.get("tool_profile", "standard"),
                    request.get("read_scope", "sandbox"),
                    request.get("template"),
                    request.get("temperature"))
                if error:
                    self.send_json({"error": error[0]}, error[1])
                else:
                    self.send_json({"created": True, "agent": {
                        "id": definition["id"],
                        "name": definition.get("name"),
                        "root_capable": definition["root_capable"],
                        "tool_profile": definition["tool_profile"],
                        "read_scope": definition["read_scope"],
                        "temperature": definition.get("temperature"),
                        "tools": definition["tools"]}}, 201)
            elif path == "/agents/update":
                detail, error = registry.update(
                    request.get("id", ""), request.get("name", ""),
                    request.get("personality", ""),
                    request.get("memory"),
                    request.get("root_capable", False),
                    request.get("tool_profile", "standard"),
                    request.get("read_scope", "sandbox"),
                    request.get("temperature"))
                if error:
                    self.send_json({"error": error[0]}, error[1])
                else:
                    self.send_json({"updated": True, "agent": detail})
            elif path == "/agents/delete":
                result, error = registry.delete(request.get("id", ""))
                if not error:
                    vector_memory.delete_agent_memories(
                        config, request.get("id", ""))
                if error:
                    self.send_json({"error": error[0]}, error[1])
                else:
                    self.send_json(result)
            elif path == "/memory/propose":
                self.send_result(memory_lib.propose(
                    config, registry,
                    request.get("agent") or default_agent,
                    request.get("session", ""), ask_brain))
            elif path == "/memory/approve":
                self.send_result(memory_lib.approve(
                    config, registry,
                    request.get("agent") or default_agent,
                    request.get("session", ""),
                    request.get("proposal", "")))
            elif path in ("/memory/add", "/memory/update",
                          "/memory/delete", "/memory/toggle"):
                self._memory_write(path, request)
            elif path == "/context/reset":
                self.send_result(reset_context(
                    config, request.get("agent") or default_agent,
                    request.get("session", ""),
                    request.get("reason", "manual")))
            elif path == "/checkpoint":
                results = checkpoint_all(registry)
                code = 200 if all(v == "saved" for v in results.values()) \
                    else 500
                self.send_json({"checkpoint": results}, code)
            elif path == "/chat/stop":
                self.send_result(cancel_chat(
                    config,
                    request.get("agent") or default_agent,
                    request.get("session", ""),
                    request.get("request_id", "")))
            elif path == "/chat":
                # Root only with a valid root token; the token is
                # forwarded to tools, never taken from the body.
                # The request and the validated token pass to
                # chat() separately, so it can refuse loudly (403)
                # when root was asked for — by the switch or by an
                # always-root agent — without a valid token,
                # instead of this layer silently dropping root.
                provided_root = self.headers.get("X-Root-Token")
                token_valid = tokens.valid_token(
                    provided_root, tokens.root_token(config))
                if request.get("stream"):
                    self._chat_stream(request, provided_root,
                                      token_valid)
                    return
                result = chat(
                    config, registry,
                    request.get("agent") or default_agent,
                    request.get("session", "default"),
                    request.get("text", ""),
                    root=bool(request.get("root", False)),
                    attachment=request.get("attachment"),
                    root_token=provided_root if token_valid else None,
                    request_id=request.get("request_id"),
                    no_memory=request.get("no_memory", False))
                self.send_result(result)
            else:
                self.send_json({"error": "not found"}, 404)

        def _memory_write(self, path, request):
            # Toggle without an agent flips the global switch;
            # every other write names its agent (memories are
            # per agent and ownership is checked in vector_memory).
            if path == "/memory/toggle" and not request.get("agent"):
                auto = vector_memory.set_global_auto(
                    config, bool(request.get("auto")))
                self.send_json({"global_auto": auto})
                return
            definition = registry.get(
                request.get("agent") or default_agent)
            if not definition:
                self.send_json({"error": "unknown agent"}, 404)
                return
            if path == "/memory/add":
                self.send_result(vector_memory.add_memory(
                    config, definition, request.get("text", "")))
            elif path == "/memory/update":
                self.send_result(vector_memory.update_memory(
                    config, definition, request.get("id", ""),
                    request.get("text", "")))
            elif path == "/memory/delete":
                self.send_result(vector_memory.delete_memory(
                    config, definition, request.get("id", "")))
            else:  # /memory/toggle with agent
                result, error = registry.set_memory_auto(
                    definition["id"], bool(request.get("auto")))
                if error:
                    self.send_json({"error": error[0]}, error[1])
                else:
                    self.send_json(result)

        def _chat_stream(self, request, provided_root, token_valid):
            """POST /chat with stream: true — SSE to the web proxy.

            delta events as the brain types, tool events when a
            tool runs, one final done event with the same result
            dict the plain /chat returns (reply, stopped, error).
            Always HTTP 200 once open; failures ride the done
            event. A client that vanishes mid-stream cancels the
            turn: emit raises, chat() sees the broken pipe through
            the token path on its next check... in practice the
            stop endpoint is the cancel path; a dead client just
            ends writes here and the turn finishes into history.
            """
            self.close_connection = True
            self.send_response(200)
            self.send_header("Content-Type",
                             "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            dead = {"gone": False}

            def emit(event):
                if dead["gone"]:
                    return
                line = ("data: " + json.dumps(
                    event, ensure_ascii=False) + "\n\n").encode()
                try:
                    self.wfile.write(line)
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    dead["gone"] = True

            result = chat(
                config, registry,
                request.get("agent") or default_agent,
                request.get("session", "default"),
                request.get("text", ""),
                root=bool(request.get("root", False)),
                attachment=request.get("attachment"),
                root_token=provided_root if token_valid else None,
                request_id=request.get("request_id"),
                emit=emit,
                no_memory=request.get("no_memory", False))
            if isinstance(result, dict):
                result.pop("http_status", None)
            emit({"type": "done", "result": result})

    return Handler


def serve(config):
    registry = Registry(config)
    port = config.get("port", 18111)
    print(f"agents on {port}: {', '.join(registry.definitions)}", flush=True)
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(config, registry))
    server.serve_forever()
