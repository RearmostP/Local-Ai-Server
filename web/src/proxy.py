"""Proxy API calls to the agents service and the model manager.

The browser only ever talks to this web service, same origin,
so there is no CORS and no service ports exposed to the phone.
Chat goes to an agent, never directly to the brain.

Auth: every upstream call carries X-Internal-Token. A root chat also
carries X-Root-Token, added here only when the browser asked for root
AND the web server already validated the CSRF token for that POST.
Neither token is ever sent to the browser.
"""
import json
import socket
import threading
import urllib.error
import urllib.request
from urllib.parse import quote


def call_json(config, url, payload=None, timeout=30, root=False):
    """GET when payload is None, POST JSON otherwise. Returns (code, obj)."""
    headers = {}
    internal = config.get("_internal_token") or ""
    if internal:
        headers["X-Internal-Token"] = internal
    if root:
        root_token = config.get("_root_token") or ""
        if root_token:
            headers["X-Root-Token"] = root_token
    if payload is None:
        request = urllib.request.Request(url, headers=headers)
    else:
        headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            url,
            data=json.dumps(payload, ensure_ascii=False).encode(),
            headers=headers,
        )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        try:
            return error.code, json.loads(error.read() or b"{}")
        except Exception:
            return error.code, {"error": f"upstream HTTP {error.code}"}
    except (socket.timeout, TimeoutError):
        return 504, {"error": "upstream timeout"}
    except Exception as error:
        # Detail (which can contain the internal upstream URL) goes
        # to the server log only; the browser gets a generic error.
        print(f"web upstream error: {type(error).__name__}: {error}",
              flush=True)
        return 502, {"error": "upstream unavailable"}


def _timeout_seconds(config, key, default, minimum):
    """Config timeout, never below the upstream's own ceiling.

    A proxy timeout shorter than the upstream operation turns a
    slow-but-working request into a browser error while the
    upstream keeps processing, inviting a duplicate resend.
    """
    try:
        value = int(config.get(key, default))
    except (TypeError, ValueError):
        value = default
    return max(value, minimum)


# One in-flight chat per agent+session. A resend (second tab, or a
# retry while a long tool loop is still running) is refused with
# 409 instead of queueing a duplicate turn in the agents service.
_chat_inflight = set()
_chat_inflight_lock = threading.Lock()


def agents_status(config):
    return call_json(config, config["agents_url"].rstrip("/") + "/status")


def agent_chat(config, request, csrf_valid=False):
    # Root is a per-chat switch from the browser (a plain bool). The
    # actual root credential is added here, server-side, only for a
    # CSRF-validated request; without that, root is forced off.
    root = bool(request.get("root", False)) and csrf_valid
    payload = {
        "agent": request.get("agent", ""),
        "session": request.get("session", "default"),
        "text": request.get("text", ""),
        "root": root,
        "attachment": request.get("attachment"),
        "request_id": request.get("request_id"),
    }
    key = (str(payload["agent"]), str(payload["session"]))
    with _chat_inflight_lock:
        if key in _chat_inflight:
            return 409, {"error": "הודעה קודמת בשיחה זו עדיין מעובדת"}
        _chat_inflight.add(key)
    try:
        # Agents cap a whole turn at chat_timeout_seconds=900;
        # the proxy must wait longer than that, plus margin.
        timeout = _timeout_seconds(
            config, "chat_proxy_timeout_seconds", 960, 930)
        return call_json(
            config, config["agents_url"].rstrip("/") + "/chat", payload,
            timeout=timeout, root=root)
    finally:
        with _chat_inflight_lock:
            _chat_inflight.discard(key)


def agent_chat_stop(config, request):
    # Same request_id the chat carried: agents cancel the turn
    # and forward the stop to the brain/engine. Short timeout:
    # the ack must not wait for the generation it is stopping.
    payload = {
        "agent": request.get("agent", ""),
        "session": request.get("session", ""),
        "request_id": request.get("request_id", ""),
    }
    return call_json(
        config, config["agents_url"].rstrip("/") + "/chat/stop",
        payload, timeout=15)


def model_memory(config):
    return call_json(config, config["model_manager_url"].rstrip("/") + "/memory")


def model_status(config):
    return call_json(config, config["model_manager_url"].rstrip("/") + "/status")


def agent_sessions(config, agent, query=""):
    url = (config["agents_url"].rstrip("/") +
           "/sessions?agent=" + quote(str(agent), safe=""))
    if query:
        url += "&q=" + quote(str(query), safe="")
    return call_json(config, url)


def agent_session(config, agent, session):
    return call_json(config, config["agents_url"].rstrip("/") +
                     "/session?agent=" + quote(str(agent), safe="") +
                     "&session=" + quote(str(session), safe=""))


def agent_session_delete(config, request):
    payload = {
        "agent": request.get("agent", ""),
        "session": request.get("session", ""),
    }
    return call_json(config, config["agents_url"].rstrip("/") + "/session/delete",
                     payload)


def agent_session_rename(config, request):
    payload = {
        "agent": request.get("agent", ""),
        "session": request.get("session", ""),
        "title": request.get("title", ""),
    }
    return call_json(config, config["agents_url"].rstrip("/") + "/session/rename",
                     payload)


def engine_start(config, request):
    # Aligned above the model manager's worst case: queueing
    # behind a 600s Ollama load, then its own start loop (180
    # polls x 2s) with a 600s Ollama load inside it, plus engine
    # stops. Default 1800s in config. The settings UI also polls
    # /api/status while this runs, so a slow load stays visible.
    timeout = _timeout_seconds(
        config, "engine_start_timeout_seconds", 1800, 1080)
    return call_json(config, config["model_manager_url"].rstrip("/") + "/start",
                     {"engine": request.get("engine", ""),
                      "model": request.get("model")}, timeout=timeout)


def engine_unload(config, request):
    # Model unload only; the engine process stays on. Basalt
    # /v1/unload and Ollama keep_alive 0 answer in seconds, but
    # verification in the manager can wait up to 30s.
    return call_json(config, config["model_manager_url"].rstrip("/") + "/unload",
                     {"engine": request.get("engine", "")}, timeout=180)


def engine_stop(config, request):
    return call_json(config, config["model_manager_url"].rstrip("/") + "/stop",
                     {"engine": request.get("engine", "")}, timeout=180)


def engine_emergency_unload(config):
    # Stops every engine and verifies VRAM drained; the internal
    # token is added by call_json, CSRF was validated by the web
    # server before this is called.
    #
    # Worst case in the model manager, per engine: stop_cmd up
    # to 60s, then terminate 15s + kill 5s, then up to 15s
    # verifying the port went quiet, plus probes. That is ~120s
    # per engine with margin, on top of one 10s checkpoint, the
    # final 30s all-quiet verification, VRAM recheck and memory
    # snapshots. The old flat 300s fit two engines; a third
    # stuck engine could pass it and the browser would see a
    # 504 while the unload kept running. Default 900s, and the
    # floor grows with the configured engine count so a config
    # value cannot reintroduce the too-short timeout.
    engines = config.get("engines")
    engine_count = len(engines) if isinstance(engines, dict) \
        and engines else 3
    minimum = 120 + 120 * engine_count
    timeout = _timeout_seconds(
        config, "emergency_unload_timeout_seconds", 900, minimum)
    return call_json(
        config,
        config["model_manager_url"].rstrip("/") + "/emergency-unload",
        {}, timeout=timeout)


def agent_create(config, request):
    payload = {
        "id": request.get("id", ""),
        "name": request.get("name", ""),
        "personality": request.get("personality", ""),
        "root_capable": bool(request.get("root_capable", False)),
        "tool_profile": request.get("tool_profile", "standard"),
        "read_scope": request.get("read_scope", "sandbox"),
        "temperature": request.get("temperature"),
        "template": request.get("template"),
    }
    return call_json(
        config, config["agents_url"].rstrip("/") + "/agents/create",
        payload)


def agent_templates(config):
    return call_json(
        config, config["agents_url"].rstrip("/") + "/agents/templates")


def agent_detail(config, agent):
    return call_json(
        config, config["agents_url"].rstrip("/") +
        "/agents/detail?agent=" + quote(str(agent), safe=""))


def agent_update(config, request):
    payload = {
        "id": request.get("id", ""),
        "name": request.get("name", ""),
        "personality": request.get("personality", ""),
        "memory": request.get("memory"),
        "root_capable": bool(request.get("root_capable", False)),
        "tool_profile": request.get("tool_profile", "standard"),
        "read_scope": request.get("read_scope", "sandbox"),
        "temperature": request.get("temperature"),
    }
    return call_json(
        config, config["agents_url"].rstrip("/") + "/agents/update",
        payload)


def agent_delete(config, request):
    return call_json(
        config, config["agents_url"].rstrip("/") + "/agents/delete",
        {"id": request.get("id", "")})


def memory_propose(config, request):
    # Brain summary only; nothing is written until David approves.
    payload = {"agent": request.get("agent", ""),
               "session": request.get("session", "")}
    return call_json(
        config, config["agents_url"].rstrip("/") + "/memory/propose",
        payload, timeout=330)


def memory_approve(config, request):
    # Reached only through the web CSRF gate: that click is
    # David's approval, the only path into memory.md.
    payload = {"agent": request.get("agent", ""),
               "session": request.get("session", ""),
               "proposal": request.get("proposal", "")}
    return call_json(
        config, config["agents_url"].rstrip("/") + "/memory/approve",
        payload)


def agent_memory_list(config, agent):
    # Automatic vector memory of one agent. Not /api/memory:
    # that name is the hardware scan from the model manager.
    return call_json(
        config, config["agents_url"].rstrip("/") +
        "/memory/list?agent=" + quote(str(agent), safe=""))


def agent_memory_delete(config, request):
    payload = {"agent": request.get("agent", ""),
               "id": request.get("id", "")}
    return call_json(
        config, config["agents_url"].rstrip("/") + "/memory/delete",
        payload)


def agent_memory_update(config, request):
    # Editing re-embeds the text upstream, so allow more than
    # the default 30s before calling it a timeout.
    payload = {"agent": request.get("agent", ""),
               "id": request.get("id", ""),
               "text": request.get("text", "")}
    return call_json(
        config, config["agents_url"].rstrip("/") + "/memory/update",
        payload, timeout=60)


def agent_memory_add(config, request):
    # Manual memory; embedding upstream, same margin as update.
    payload = {"agent": request.get("agent", ""),
               "text": request.get("text", "")}
    return call_json(
        config, config["agents_url"].rstrip("/") + "/memory/add",
        payload, timeout=60)


def agent_memory_toggle(config, request):
    # No agent field at all = the global switch; with agent =
    # that agent's own switch. The distinction is the API, so
    # an absent/empty agent must not be forwarded as "".
    payload = {"auto": request.get("auto")}
    if request.get("agent"):
        payload["agent"] = request["agent"]
    return call_json(
        config, config["agents_url"].rstrip("/") + "/memory/toggle",
        payload)


def context_reset(config, request):
    payload = {"agent": request.get("agent", ""),
               "session": request.get("session", ""),
               "reason": request.get("reason", "manual")}
    return call_json(
        config, config["agents_url"].rstrip("/") + "/context/reset",
        payload, timeout=20)


def agent_chat_stream(config, request, csrf_valid=False, emit=None):
    """Streaming chat: forward agents SSE lines as they arrive.

    emit(bytes) writes one chunk to the browser. A heartbeat
    comment goes out every 15 idle seconds (tool running, brain
    thinking) so Tailscale Serve and the Android tsnet bridge
    never see a dead connection. Same one-in-flight guard and
    root-token rule as agent_chat. Errors before the stream
    opens still arrive as an SSE error event: once the browser
    asked for a stream, the answer is a stream.
    """
    import http.client
    import queue
    from urllib.parse import urlsplit

    root = bool(request.get("root", False)) and csrf_valid
    payload = {
        "agent": request.get("agent", ""),
        "session": request.get("session", "default"),
        "text": request.get("text", ""),
        "root": root,
        "attachment": request.get("attachment"),
        "request_id": request.get("request_id"),
        "stream": True,
    }
    key = (str(payload["agent"]), str(payload["session"]))
    with _chat_inflight_lock:
        if key in _chat_inflight:
            emit(_sse_event({"type": "done", "result": {
                "error": "הודעה קודמת בשיחה זו עדיין מעובדת"}}))
            return
        _chat_inflight.add(key)
    lines = queue.Queue()

    def reader():
        headers = {"Content-Type": "application/json",
                   "Accept": "text/event-stream"}
        internal = config.get("_internal_token") or ""
        if internal:
            headers["X-Internal-Token"] = internal
        if root:
            root_token = config.get("_root_token") or ""
            if root_token:
                headers["X-Root-Token"] = root_token
        parts = urlsplit(config["agents_url"].rstrip("/") + "/chat")
        connection = http.client.HTTPConnection(
            parts.hostname, parts.port, timeout=960)
        try:
            connection.request(
                "POST", parts.path or "/",
                body=json.dumps(payload, ensure_ascii=False).encode(),
                headers=headers)
            response = connection.getresponse()
            if response.status != 200:
                response.read(65536)
                lines.put(_sse_event({"type": "done", "result": {
                    "error": "upstream unavailable"}}))
                return
            while True:
                line = response.readline()
                if not line:
                    break
                lines.put(line)
        except Exception as error:
            print(f"web chat stream error: {type(error).__name__}: "
                  f"{error}", flush=True)
            lines.put(_sse_event({"type": "done", "result": {
                "error": "upstream unavailable"}}))
        finally:
            lines.put(None)
            try:
                connection.close()
            except Exception:
                pass

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    try:
        while True:
            try:
                line = lines.get(timeout=15)
            except queue.Empty:
                emit(b": heartbeat\n\n")
                continue
            if line is None:
                break
            emit(line)
    finally:
        with _chat_inflight_lock:
            _chat_inflight.discard(key)


def _sse_event(event):
    return ("data: " + json.dumps(event, ensure_ascii=False)
            + "\n\n").encode()
