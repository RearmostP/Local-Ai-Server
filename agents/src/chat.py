"""Chat through an agent, with a tool loop.

The agent builds the prompt from its hierarchy, sends it to the
brain through the model manager with tool definitions from the
tools service, executes the brain's tool calls through the tools
service, feeds results back, and repeats until the brain answers
or the round limit hits. Nobody talks to the brain directly, and
the agent itself never touches files or shell: the tools service
checks permissions and executes.

A user stop (POST /chat/stop with the chat's request_id) cancels
the turn server-side: the token closes the HTTP connection to the
model manager (which closes its connection to the engine), the
turn ends with a clear "[התשובה נעצרה]" assistant note in the
session instead of a partial or orphaned turn, and the reply
carries "stopped": true. There is no partial text: generation is
not streamed, so stopped means stopped, not half an answer.

History order is protected three ways: one lock per session
serializes chats on the same session; the user message is written
to the session only after the brain first answers, so a brain
failure never leaves an orphan user message; and if a later round
fails, an assistant error note closes the turn. The final round
never executes tool calls, and an empty reply becomes a fallback
message instead of silence.

One deadline covers the whole turn, enforced inside the tool loop
too: every brain and tool call gets a timeout capped by the time
remaining, checked before each call. The context budget is
re-counted before every brain call (tool definitions included) and
tool results are capped, so rounds cannot grow the prompt past
prompt_budget_chars. Brain failure is HTTP 502, or 504 on timeout,
never 200; error text returned to the client or written to history
is generic, with the real exception only in the private server log.
Any unexpected exception becomes a JSON 500 and removes an
attachment that never reached the history.
"""
import json
import os
import socket
import threading
import time
import urllib.error

import attachments as attachments_lib
import errors
import tokens
import tools_client
import vector_memory
from cancellation import (CancelledError, CancellationRegistry,
                          cancellable_json_request,
                          cancellable_stream_request, valid_request_id)
from prompt import budget_from, build_prompt, enforce_budget, truncate_middle
from workspace import (agent_home, append_session, conversation_dir,
                       ensure_agent, ensure_conversation, load_session,
                       safe_session_id, session_no_memory)

TOOL_GUIDANCE = (
    "You have tools. Use them when the task needs files, commands or "
    "current web information, instead of guessing. Prefer the narrow "
    "tool that matches: read_file, list_dir, edit_file, write_file, "
    "exec, web_search, web_fetch. After tool results, answer in the "
    "user's language."
)

READONLY_TOOL_GUIDANCE = (
    "You are a readonly agent: your only tools are read_file and "
    "list_dir, enforced by the tools service. You cannot write, "
    "edit, execute or fetch from the web, even if asked; report "
    "findings and proposed fixes instead. After tool results, "
    "answer in the user's language."
)

# Forwarding a stop to the model manager is what actually halts
# generation there; one dropped attempt must not leave the engine
# running until its timeout. Short bounded retry: three attempts,
# each capped, small backoff between them.
CANCEL_FORWARD_ATTEMPTS = 3
CANCEL_FORWARD_TIMEOUT_SECONDS = 2
CANCEL_FORWARD_BACKOFF_SECONDS = (0.25, 0.5)

FALLBACK_REPLY = ("לא הצלחתי להשלים תשובה בסבב הזה. "
                  "נסה שוב, או בקש ממני להמשיך מהנקודה הזאת.")
STOPPED_REPLY = "[התשובה נעצרה]"

# One registry for this process: /chat registers its request_id,
# /chat/stop cancels it (and forwards the stop to the brain).
_cancellations = CancellationRegistry()

DEFAULT_TOOL_RESULT_MAX_CHARS = 14_000

# One lock per (workspace, session): same-session chats serialize,
# different sessions still run in parallel.
_session_locks = {}
_session_locks_guard = threading.Lock()


class _SessionLock:
    """One lock per session, removed when the last user leaves.

    Refcounted under the guard so the dict cannot grow forever
    with one entry per chat ever opened.
    """

    def __init__(self, workspace, session_id, token=None):
        self.token = token
        self.key = (os.path.realpath(workspace), session_id)
        with _session_locks_guard:
            entry = _session_locks.get(self.key)
            if entry is None:
                entry = [threading.Lock(), 0]
                _session_locks[self.key] = entry
            entry[1] += 1
            self.entry = entry

    def __enter__(self):
        # Poll the lock so a stop also releases a queued turn
        # instead of waiting for the turn ahead of it to finish.
        try:
            while not self.entry[0].acquire(timeout=0.2):
                if self.token is not None:
                    self.token.raise_if_cancelled()
        except BaseException:
            with _session_locks_guard:
                self.entry[1] -= 1
                if self.entry[1] <= 0:
                    _session_locks.pop(self.key, None)
            raise
        return self

    def __exit__(self, *exc):
        self.entry[0].release()
        with _session_locks_guard:
            self.entry[1] -= 1
            if self.entry[1] <= 0:
                _session_locks.pop(self.key, None)
        return False


def _config_int(config, key, default, minimum):
    try:
        return max(minimum, int(config.get(key, default)))
    except (TypeError, ValueError, AttributeError):
        return default


def capped_timeout(cap_seconds, deadline, now=None):
    """Timeout for one call: the cap, or time left, whichever less.

    None when the deadline already passed, so the caller stops
    instead of starting a call the turn has no time for.
    """
    remaining = deadline - (time.monotonic() if now is None else now)
    if remaining <= 0:
        return None
    return min(cap_seconds, remaining)


def brain_http_status(error):
    """502 for a failed brain, 504 when it timed out."""
    if isinstance(error, urllib.error.HTTPError):
        return 504 if error.code == 504 else 502
    if isinstance(error, (TimeoutError, socket.timeout)):
        return 504
    if isinstance(error, urllib.error.URLError):
        reason = getattr(error, "reason", None)
        if isinstance(reason, (TimeoutError, socket.timeout)):
            return 504
        if "timed out" in str(reason).lower():
            return 504
    return 502


def ask_brain(config, definition, messages, tools, timeout=600,
              request_id=None, token=None):
    headers = tokens.internal_headers(config)
    if headers is None:
        raise RuntimeError("internal token missing, call not sent")
    headers["Content-Type"] = "application/json"
    brain_url = config["model_manager_url"].rstrip("/") + "/chat"
    # No model named: the brain is interchangeable, the model
    # manager routes to whichever engine is loaded.
    payload = {
        "messages": messages,
        "tools": tools,
        "request_id": request_id,
        "timeout_seconds": timeout,
    }
    if definition.get("temperature") is not None:
        payload["temperature"] = definition["temperature"]
    status, data = cancellable_json_request(
        "POST", brain_url, payload=payload, headers=headers,
        timeout=timeout, token=token)
    if status != 200 and isinstance(data, dict):
        data.setdefault("http_status", status)
    return data


def ask_brain_stream(config, definition, messages, tools, timeout=600,
                     request_id=None, token=None, emit=None):
    """Streaming ask_brain: delta events forwarded as they land.

    Same return shape as ask_brain (assembled content + message
    with tool_calls, or cancelled/error with partial content).
    The model manager streams SSE; a stream that ends without a
    done event is a brain failure, never a silent empty answer.
    """
    headers = tokens.internal_headers(config)
    if headers is None:
        raise RuntimeError("internal token missing, call not sent")
    headers["Content-Type"] = "application/json"
    brain_url = config["model_manager_url"].rstrip("/") + "/chat"
    payload = {
        "messages": messages,
        "tools": tools,
        "request_id": request_id,
        "timeout_seconds": timeout,
        "stream": True,
    }
    if definition.get("temperature") is not None:
        payload["temperature"] = definition["temperature"]
    result = {}

    def on_line(line):
        text = line.decode("utf-8", "replace").strip()
        if not text.startswith("data:"):
            return
        data = text[5:].strip()
        if not data:
            return
        try:
            event = json.loads(data)
        except ValueError:
            return
        if event.get("type") == "delta" and emit is not None:
            emit(event)
        elif event.get("type") == "done":
            result.update(event.get("result") or {})

    status, error_body = cancellable_stream_request(
        "POST", brain_url, payload=payload, headers=headers,
        timeout=timeout, token=token, on_line=on_line)
    if status != 200:
        errors.log_private(f"brain stream HTTP {status}", error_body)
        return {"error": "brain unavailable", "http_status": 502}
    if not result:
        return {"error": "brain stream ended early",
                "http_status": 502}
    return result


def _forward_cancel(config, request_id):
    """Forward one stop to the model manager, with a short retry.

    True only when the model manager confirmed the cancel. A
    transient failure (connection reset, a 5xx while it restarts)
    is retried a bounded number of times: giving up after one
    attempt would leave the engine generating until its timeout
    even though the local turn already stopped. No internal token
    means nothing is sent at all (fail closed), and retrying
    cannot fix that, so it returns False immediately.
    """
    headers = tokens.internal_headers(config)
    if headers is None:
        return False
    url = config["model_manager_url"].rstrip("/") + "/chat/cancel"
    last_error = None
    for attempt in range(CANCEL_FORWARD_ATTEMPTS):
        if attempt:
            time.sleep(CANCEL_FORWARD_BACKOFF_SECONDS[
                min(attempt - 1,
                    len(CANCEL_FORWARD_BACKOFF_SECONDS) - 1)])
        try:
            status, data = cancellable_json_request(
                "POST", url, payload={"request_id": request_id},
                headers=headers,
                timeout=CANCEL_FORWARD_TIMEOUT_SECONDS)
            if status == 200 and data.get("cancelled"):
                return True
            last_error = RuntimeError(
                f"brain cancel HTTP {status}: {data!r:.200}")
        except Exception as error:
            last_error = error
    errors.log_private("brain cancel forward failed", last_error)
    return False


def cancel_chat(config, agent_id, session_id, request_id):
    """Stop one in-flight turn, here and at the brain.

    The local token closes this service's connection to the model
    manager; forwarding the stop (with retry, see _forward_cancel)
    makes the model manager close its connection to the engine,
    which is what actually halts generation. Forwarding happens
    even when the turn has not registered here yet: both
    registries keep a tombstone, so the chat stops the moment it
    arrives at either service.

    An invalid session id does not block the stop: the request_id
    is the identity of the turn, and refusing on a malformed
    session would leave an active turn running. The session is
    then simply left out of the ownership metadata (the agent
    still must match), and the reply says session_valid: false.
    """
    if not valid_request_id(request_id):
        return {"error": "invalid request_id", "http_status": 400}
    session_valid = True
    try:
        session_id = safe_session_id(session_id)
    except ValueError:
        session_valid = False
        session_id = ""
    metadata = {"agent": agent_id}
    if session_valid:
        metadata["session"] = session_id
    active, recorded = _cancellations.cancel(request_id, metadata)
    brain_recorded = _forward_cancel(config, request_id)
    return {"cancelled": recorded, "active": active,
            "brain_cancelled": brain_recorded,
            "session_valid": session_valid,
            "request_id": request_id}

def chat(config, registry, agent_id, session_id, text, root=False,
         attachment=None, root_token=None, request_id=None, emit=None,
         no_memory=False):
    # Root is a per-chat switch from the interface, honored only
    # when the server validated the X-Root-Token header and passes
    # the token here to forward to the tools service. It is not
    # operating system root access.
    definition = registry.get(agent_id)
    if not definition:
        return {"error": f"unknown agent: {agent_id}", "http_status": 404}
    if not isinstance(text, str):
        return {"error": "text must be a string", "http_status": 400}
    if not isinstance(no_memory, bool):
        return {"error": "no_memory must be a boolean",
                "http_status": 400}
    try:
        session_id = safe_session_id(session_id)
    except ValueError as error:
        return {"error": str(error), "http_status": 400}
    # Root enforcement, all three gates: the agent must be
    # root_capable (agent.json wins over the config seed, see
    # registry.py), root must be requested (switch) or
    # the agent is always-root, and a validated root token must
    # be present. Every failure is refused loudly with 403, never
    # silently downgraded: an always-root agent without a valid
    # token does not quietly run unprivileged (its tools would
    # fail mid-turn), and neither does a root switch flipped
    # without one. root_token reaches here only after the server
    # validated the X-Root-Token header.
    wants_root = bool(root or definition.get("root"))
    if wants_root and not definition.get("root_capable"):
        return {"error": f"agent {agent_id} is not root_capable",
                "http_status": 403}
    if wants_root and not root_token:
        return {"error": "root requires a valid X-Root-Token",
                "http_status": 403}
    root = wants_root

    if request_id is not None and not valid_request_id(request_id):
        return {"error": "invalid request_id", "http_status": 400}
    try:
        workspace = ensure_agent(agent_home(config, definition),
                                 definition)
        ensure_conversation(workspace, session_id)
        # Test/internal exclusion (David's rule): flag, prefix
        # or sticky meta marker -> no extraction, no retrieval.
        no_memory = session_no_memory(
            workspace, session_id, requested=no_memory)
    except Exception as error:
        errors.log_private("ensure_agent failed", error)
        return {"error": "internal error", "http_status": 500}
    token = None
    if request_id:
        try:
            token = _cancellations.register(
                request_id, {"agent": agent_id, "session": session_id})
        except ValueError:
            return {"error": "request_id already in flight",
                    "http_status": 409}
    try:
        with _SessionLock(workspace, session_id, token=token):
            return _chat_locked(config, definition, agent_id, session_id,
                                text, root, attachment, root_token,
                                workspace, token=token,
                                request_id=request_id, emit=emit,
                                no_memory=no_memory)
    except CancelledError:
        # Stopped while queued behind another turn on this
        # session: this turn never started, nothing was written.
        return {"agent": agent_id, "reply": STOPPED_REPLY,
                "stopped": True, "tool_events": []}
    finally:
        _cancellations.unregister(token)


def _chat_locked(config, definition, agent_id, session_id, text, root,
                 attachment, root_token, workspace, token=None,
                 request_id=None, emit=None, no_memory=False):
    # Wrapper: any unexpected exception anywhere in the turn (also
    # before the brain loop, e.g. load_session/build_prompt) becomes
    # a JSON 500, and an attachment that never reached the history
    # is removed instead of orphaned until retention cleanup.
    state = {"saved": None, "user_persisted": False, "events": [],
             "user_message": None, "layers": None,
             "assistant_persisted": False, "reply": None,
             "partial": ""}
    try:
        return _chat_turn(config, definition, agent_id, session_id,
                          text, root, attachment, root_token, workspace,
                          state, token=token, request_id=request_id,
                          emit=emit, no_memory=no_memory)
    except CancelledError:
        # Clear stopped state in history: the user message (with
        # its attachment) plus a stopped note, never an orphan
        # user message and never a half-written reply. A reply
        # that already landed before the stop stays as it is.
        if state["assistant_persisted"]:
            return {"agent": agent_id, "reply": state["reply"],
                    "layers": state["layers"], "root": root,
                    "tool_events": state["events"]}
        partial = (state.get("partial") or "").strip()
        stopped_reply = (partial + "\n\n" + STOPPED_REPLY
                         if partial else STOPPED_REPLY)
        try:
            if not state["user_persisted"] and state["user_message"]:
                append_session(workspace, session_id,
                               state["user_message"])
                state["user_persisted"] = True
            if state["user_persisted"]:
                append_session(workspace, session_id, {
                    "role": "assistant", "content": stopped_reply})
            elif state.get("saved") and state["saved"].get("path"):
                try:
                    os.remove(state["saved"]["path"])
                except OSError:
                    pass
        except Exception as append_error:
            errors.log_private("stopped note append failed", append_error)
        return {"agent": agent_id, "reply": stopped_reply,
                "stopped": True, "layers": state["layers"],
                "root": root, "tool_events": state["events"]}
    except Exception as error:
        errors.log_private("chat turn failed", error)
        saved = state.get("saved")
        if not state["user_persisted"] and saved and saved.get("path"):
            try:
                os.remove(saved["path"])
            except OSError:
                pass
        if state["user_persisted"]:
            try:
                append_session(workspace, session_id, {
                    "role": "assistant",
                    "content": "[שגיאה: internal error]"})
            except Exception as append_error:
                errors.log_private("error note append failed", append_error)
        return {"error": "internal error", "http_status": 500,
                "tool_events": state["events"]}


def _chat_turn(config, definition, agent_id, session_id, text, root,
               attachment, root_token, workspace, state, token=None,
               request_id=None, emit=None, no_memory=False):
    # Whole-turn deadline from the start, not per round and not
    # only between rounds: attachment, prompt, definitions, brain
    # and every single tool call all draw from the same budget.
    turn_deadline = time.monotonic() + _config_int(
        config, "chat_timeout_seconds", 900, 30)
    budget = budget_from(config)
    tool_result_cap = _config_int(
        config, "tool_result_max_chars",
        DEFAULT_TOOL_RESULT_MAX_CHARS, 200)

    # Save the attachment to disk first, so the path is in the message
    # and the agent can read the file with tools later.
    try:
        saved = attachments_lib.save_attachment(
            config, workspace, attachment, agent_id=agent_id,
            session_id=session_id)
    except ValueError as error:
        return {"error": str(error), "http_status": 400}
    state["saved"] = saved
    attach_part = attachments_lib.describe(config, attachment, saved)
    user_content = f"{text}\n{attach_part}".strip() if attach_part else text
    user_message = {"role": "user", "content": user_content}
    state["user_message"] = user_message
    if token is not None:
        token.raise_if_cancelled()

    # History in memory first: the user message reaches the session
    # file only after the brain answers once (see module docstring).
    # Session stays plain text: no base64 in the jsonl history.
    history = load_session(workspace, session_id)
    built = build_prompt(workspace, history + [user_message],
                         budget_chars=budget)
    state["layers"] = built["layers"]
    messages = built["messages"]

    # Vision: only the current (last) user message gets the image as a
    # content list. Old history stays text. Done after build_prompt so
    # layers and prompt building are untouched.
    vision = attachments_lib.vision_message(attachment, user_content)
    if vision:
        for index in range(len(messages) - 1, -1, -1):
            if messages[index].get("role") == "user":
                messages[index] = {"role": "user", "content": vision}
                break

    events = state["events"]
    context_truncations = 0

    def brain_failed(error_text, http_status=502):
        # Close the turn if the user message is already on disk, so
        # history never ends on an unanswered user message. If it
        # never reached disk, the saved attachment is orphaned:
        # delete it instead of leaving garbage for cleanup.
        # error_text is generic/sanitized by the caller: no internal
        # URL or path reaches the client or the history.
        if not state["user_persisted"] and saved and saved.get("path"):
            try:
                os.remove(saved["path"])
            except OSError:
                pass
        if state["user_persisted"]:
            append_session(workspace, session_id, {
                "role": "assistant",
                "content": f"[שגיאה: {error_text}]"})
        return {"error": error_text, "http_status": http_status,
                "layers": built["layers"], "tool_events": events,
                "context_truncations": context_truncations}

    definitions_timeout = capped_timeout(10, turn_deadline)
    if definitions_timeout is None:
        return brain_failed("chat timed out", 504)
    tools, tools_error = tools_client.definitions(
        config, definition.get("tools", []), timeout=definitions_timeout,
        token=token)
    if definition.get("tool_profile") not in ("standard", "readonly"):
        # Unknown profile fails closed (registry offered no tools,
        # tools service would refuse calls); tell the brain why
        # instead of letting it believe tools merely vanished.
        tools, tools_error = [], "agent has an unknown tool profile"
    sandbox = conversation_dir(workspace, session_id)
    if definition.get("tool_profile") == "readonly" and \
            definition.get("read_scope") == "system":
        # Supported broad-review mode: the tools service lets
        # this agent read/list the whole system tree (sensitive
        # paths excluded) and refuses every write tool. Say so,
        # with the root path, instead of the closed-sandbox note
        # that would make the brain believe it cannot review.
        system_root = config.get("_root_dir", "")
        sandbox_note = (
            "You are readonly with system read scope. read_file "
            "and list_dir may read anywhere under the system "
            f"root {system_root} (use absolute paths, or paths "
            "relative to that root), except secrets/token files, "
            "logs, runtime data, and agents' conversations and "
            "memory, which the tools service excludes. "
            f"This conversation's folder is {sandbox} and your "
            f"own agent workspace is {workspace}/workspace. "
            "Long-term memory reaches you as retrieved facts "
            "below, when relevant.")
    elif definition.get("tool_profile") == "readonly":
        sandbox_note = (
            "This conversation is a closed sandbox. Its folder is "
            f"{sandbox} (read attached files from attachments/ by "
            "their full path; relative tool paths land in files/). "
            f"Your own agent workspace is {workspace}/workspace. "
            "Other conversations are not visible to you; long-term "
            "memory reaches you as retrieved facts below, "
            "when relevant.")
    else:
        sandbox_note = (
            "This conversation is a closed sandbox. Its folder is "
            f"{sandbox} (write into its files/ folder, read attached "
            "files from attachments/ by their full path; relative "
            "tool paths land in files/, the sandbox root itself is "
            "not writable). "
            f"Your own agent workspace is {workspace}/workspace. "
            "Other conversations are not visible to you; long-term "
            "memory reaches you as retrieved facts below, "
            "when relevant.")
    messages = [{"role": "system", "content": sandbox_note}] + messages
    if tools:
        guidance = {"role": "system", "content":
                    READONLY_TOOL_GUIDANCE
                    if definition.get("tool_profile") == "readonly"
                    else TOOL_GUIDANCE}
        messages = [guidance] + messages
    elif tools_error:
        # Never let the brain believe it has tools it does not.
        messages = [{"role": "system", "content":
                     "Tools are unavailable in this session "
                     f"({tools_error}). Answer without tools and "
                     "say so if the task needs them."}] + messages
    # Automatic vector memory: relevant facts from earlier
    # conversations of this agent, injected as a system layer.
    # Soft-fail inside vector_memory: Qdrant down means no layer,
    # never a failed turn. Approved memory.md is imported once
    # in the background so retrieval finds it too.
    if not no_memory:
        threading.Thread(
            target=vector_memory.import_memory_md,
            args=(config, definition, workspace),
            daemon=True).start()
    facts = vector_memory.retrieve(
        config, definition, text, session_id=session_id,
        no_memory=no_memory)
    if facts:
        state["layers"] = (state["layers"] or []) + ["vector-memory"]
        layer = {"role": "system",
                 "content": vector_memory.prompt_layer(facts)}
        insert_at = next(
            (i for i, m in enumerate(messages)
             if m.get("role") != "system"), len(messages))
        messages.insert(insert_at, layer)
    tools_chars = len(json.dumps(tools, ensure_ascii=False)) if tools else 0

    max_rounds = _config_int(config, "max_tool_rounds", 12, 1)
    reply = ""

    for round_no in range(max_rounds):
        if token is not None:
            token.raise_if_cancelled()
        last = round_no == max_rounds - 1
        if last and tools and events:
            messages.append({"role": "user", "content":
                "Stop using tools now. Write your final answer from "
                "everything you have already read."})
        # Re-count the budget every round: tool results and tool
        # calls appended since build_prompt count too, and so do
        # the tool definitions sent with this round.
        messages, truncated = enforce_budget(
            messages, budget,
            extra_chars=0 if last else tools_chars)
        context_truncations += truncated
        brain_timeout = capped_timeout(600, turn_deadline)
        if brain_timeout is None:
            return brain_failed("chat timed out", 504)
        # Words already shown this turn (preamble before a tool
        # call included): the saved reply matches what David saw.
        if emit is not None and state["partial"] and events and \
                not state["partial"].endswith("\n"):
            state["partial"] += "\n\n"
            emit({"type": "delta", "text": "\n\n"})

        def emit_delta(event):
            if event.get("type") == "delta":
                state["partial"] += event.get("text") or ""
            if emit is not None:
                emit(event)

        try:
            if emit is not None:
                result = ask_brain_stream(
                    config, definition, messages,
                    [] if last else tools,
                    timeout=brain_timeout,
                    request_id=request_id, token=token,
                    emit=emit_delta)
            else:
                result = ask_brain(config, definition, messages,
                                   [] if last else tools,
                                   timeout=brain_timeout,
                                   request_id=request_id, token=token)
        except CancelledError:
            raise
        except Exception as error:
            if token is not None and token.cancelled:
                raise CancelledError("request cancelled") from None
            errors.log_private("brain call failed", error)
            status = brain_http_status(error)
            return brain_failed(
                "brain timed out" if status == 504 else "brain unavailable",
                status)
        if not isinstance(result, dict):
            errors.log_private("brain invalid response",
                               repr(result)[:200])
            return brain_failed("brain returned an invalid response")
        if result.get("cancelled"):
            raise CancelledError("request cancelled")
        if result.get("error"):
            errors.log_private("brain returned error", result["error"])
            detail = errors.sanitize(result["error"])
            status = result.get("http_status")
            if status not in (502, 504):
                status = 504 if "timed out" in detail.lower() else 502
            return brain_failed(detail or "brain error", status)

        if not state["user_persisted"]:
            append_session(workspace, session_id, user_message)
            state["user_persisted"] = True

        message = result.get("message") or {}
        if not isinstance(message, dict):
            message = {}
        calls = message.get("tool_calls") or []
        if not calls or last:
            # Final round: tool calls are never executed here, their
            # results could not be read anyway. Empty content (with
            # or without ignored calls) becomes the fallback reply.
            reply = result.get("content") or message.get("content") or ""
            if emit is not None and state["partial"].strip():
                reply = state["partial"]
            if not isinstance(reply, str) or not reply.strip():
                reply = FALLBACK_REPLY
            break

        messages.append(message)
        for call in calls:
            if not isinstance(call, dict):
                continue
            function = call.get("function") or {}
            if not isinstance(function, dict):
                function = {}
            name = function.get("name", "")
            try:
                arguments = json.loads(function.get("arguments") or "{}")
            except (json.JSONDecodeError, TypeError):
                arguments = {}
            if not isinstance(arguments, dict):
                arguments = {}
            # Deadline inside the round, before every tool call:
            # several slow calls in one round share the turn budget,
            # each capped at the time actually remaining.
            tool_timeout = capped_timeout(
                tools_client.DEFAULT_CALL_TIMEOUT, turn_deadline)
            if tool_timeout is None:
                return brain_failed("chat timed out", 504)
            if token is not None:
                token.raise_if_cancelled()
            if emit is not None:
                emit({"type": "tool", "tool": name})
            try:
                output = tools_client.call(
                    config, agent_id, root, name, arguments,
                    root_token=root_token, timeout=tool_timeout,
                    token=token, session_id=session_id)
            except CancelledError:
                events.append({"tool": name,
                               "arguments": _event_arguments(arguments),
                               "root": bool(root),
                               "result_head": "[stopped]"})
                raise
            if not isinstance(output, str):
                output = str(output)
            # Cap each result here too, not only in the tools
            # service, so the next round starts from a known size.
            output = truncate_middle(output, tool_result_cap)
            events.append({"tool": name,
                           "arguments": _event_arguments(arguments),
                           "root": bool(root),
                           "result_head": output[:200]})
            if token is not None:
                token.raise_if_cancelled()
            messages.append({
                "role": "tool",
                "tool_call_id": call.get("id", name),
                "content": output,
            })

    if not reply.strip():
        reply = FALLBACK_REPLY
    if token is not None:
        token.raise_if_cancelled()
    append_session(workspace, session_id,
                   {"role": "assistant", "content": reply})
    state["assistant_persisted"] = True
    state["reply"] = reply
    # Automatic memory extraction runs after the reply is saved,
    # debounced in a background thread; it never delays the chat.
    vector_memory.schedule_extraction(
        config, definition, session_id, text, reply, ask_brain,
        no_memory=no_memory)
    return {"agent": agent_id, "reply": reply, "layers": state["layers"],
            "root": root, "no_memory": bool(no_memory),
            "tool_events": events,
            "dropped_messages": built.get("dropped_messages", 0),
            "context_truncations": context_truncations}


def _event_arguments(arguments):
    """Tool arguments for the client event, long values trimmed."""
    trimmed = {}
    for key, value in arguments.items():
        if isinstance(value, str) and len(value) > 500:
            value = value[:500] + "…"
        trimmed[key] = value
    return trimmed
