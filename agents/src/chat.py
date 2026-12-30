"""Chat through an agent, with a tool loop.

The agent builds the prompt from its hierarchy, sends it to the
brain through the model manager with tool definitions from the
tools service, executes the brain's tool calls through the tools
service, feeds results back, and repeats until the brain answers
or the round limit hits. Nobody talks to the brain directly, and
the agent itself never touches files or shell: the tools service
checks permissions and executes.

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
import urllib.request

import attachments as attachments_lib
import errors
import tokens
import tools_client
from prompt import budget_from, build_prompt, enforce_budget, truncate_middle
from workspace import (append_session, ensure_workspace, load_session,
                       safe_session_id, workspace_of)

TOOL_GUIDANCE = (
    "You have tools. Use them when the task needs files, commands or "
    "current web information, instead of guessing. Prefer the narrow "
    "tool that matches: read_file, list_dir, edit_file, write_file, "
    "exec, web_search, web_fetch. After tool results, answer in the "
    "user's language."
)

FALLBACK_REPLY = ("לא הצלחתי להשלים תשובה בסבב הזה. "
                  "נסה שוב, או בקש ממני להמשיך מהנקודה הזאת.")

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

    def __init__(self, workspace, session_id):
        self.key = (os.path.realpath(workspace), session_id)
        with _session_locks_guard:
            entry = _session_locks.get(self.key)
            if entry is None:
                entry = [threading.Lock(), 0]
                _session_locks[self.key] = entry
            entry[1] += 1
            self.entry = entry

    def __enter__(self):
        self.entry[0].acquire()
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


def ask_brain(config, definition, messages, tools, timeout=600):
    headers = tokens.internal_headers(config)
    if headers is None:
        raise RuntimeError("internal token missing, call not sent")
    headers["Content-Type"] = "application/json"
    brain_url = config["model_manager_url"].rstrip("/") + "/chat"
    payload = json.dumps({
        "model": definition.get("model"),
        "messages": messages,
        "tools": tools,
    }).encode()
    request = urllib.request.Request(brain_url, data=payload, headers=headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read())


def chat(config, registry, agent_id, session_id, text, root=False,
         attachment=None, root_token=None):
    # Root is a per-chat switch from the interface, honored only
    # when the server validated the X-Root-Token header and passes
    # the token here to forward to the tools service. It is not
    # operating system root access.
    definition = registry.get(agent_id)
    if not definition:
        return {"error": f"unknown agent: {agent_id}", "http_status": 404}
    if not isinstance(text, str):
        return {"error": "text must be a string", "http_status": 400}
    try:
        session_id = safe_session_id(session_id)
    except ValueError as error:
        return {"error": str(error), "http_status": 400}
    # Root enforcement, all three gates: the agent must be
    # root_capable in config, root must be requested (switch) or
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

    try:
        workspace = ensure_workspace(workspace_of(config, definition))
    except Exception as error:
        errors.log_private("ensure_workspace failed", error)
        return {"error": "internal error", "http_status": 500}
    with _SessionLock(workspace, session_id):
        return _chat_locked(config, definition, agent_id, session_id,
                            text, root, attachment, root_token, workspace)


def _chat_locked(config, definition, agent_id, session_id, text, root,
                 attachment, root_token, workspace):
    # Wrapper: any unexpected exception anywhere in the turn (also
    # before the brain loop, e.g. load_session/build_prompt) becomes
    # a JSON 500, and an attachment that never reached the history
    # is removed instead of orphaned until retention cleanup.
    state = {"saved": None, "user_persisted": False, "events": []}
    try:
        return _chat_turn(config, definition, agent_id, session_id,
                          text, root, attachment, root_token, workspace,
                          state)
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
               attachment, root_token, workspace, state):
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

    # History in memory first: the user message reaches the session
    # file only after the brain answers once (see module docstring).
    # Session stays plain text: no base64 in the jsonl history.
    history = load_session(workspace, session_id)
    built = build_prompt(workspace, history + [user_message],
                         budget_chars=budget)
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
        config, definition.get("tools", []), timeout=definitions_timeout)
    if tools:
        guidance = {"role": "system", "content": TOOL_GUIDANCE}
        messages = [guidance] + messages
    elif tools_error:
        # Never let the brain believe it has tools it does not.
        messages = [{"role": "system", "content":
                     "Tools are unavailable in this session "
                     f"({tools_error}). Answer without tools and "
                     "say so if the task needs them."}] + messages
    tools_chars = len(json.dumps(tools, ensure_ascii=False)) if tools else 0

    max_rounds = _config_int(config, "max_tool_rounds", 12, 1)
    reply = ""

    for round_no in range(max_rounds):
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
        try:
            result = ask_brain(config, definition, messages,
                               [] if last else tools,
                               timeout=brain_timeout)
        except Exception as error:
            errors.log_private("brain call failed", error)
            status = brain_http_status(error)
            return brain_failed(
                "brain timed out" if status == 504 else "brain unavailable",
                status)
        if not isinstance(result, dict):
            errors.log_private("brain invalid response",
                               repr(result)[:200])
            return brain_failed("brain returned an invalid response")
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
            output = tools_client.call(
                config, agent_id, root, name, arguments,
                root_token=root_token, timeout=tool_timeout)
            if not isinstance(output, str):
                output = str(output)
            # Cap each result here too, not only in the tools
            # service, so the next round starts from a known size.
            output = truncate_middle(output, tool_result_cap)
            events.append({"tool": name,
                           "arguments": _event_arguments(arguments),
                           "root": bool(root),
                           "result_head": output[:200]})
            messages.append({
                "role": "tool",
                "tool_call_id": call.get("id", name),
                "content": output,
            })

    if not reply.strip():
        reply = FALLBACK_REPLY
    append_session(workspace, session_id,
                   {"role": "assistant", "content": reply})
    return {"agent": agent_id, "reply": reply, "layers": built["layers"],
            "root": root, "tool_events": events,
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
