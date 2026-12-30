"""Talk to the tools service.

The agent has no direct file or shell access. It asks the tools
service, which checks permissions and executes. Tool definitions
come from the tools service, filtered by what the agent may use.

Every call carries X-Internal-Token. X-Root-Token is attached only
when root was authorized by the incoming request's root token;
without an internal token nothing is sent at all (fail closed).

Errors never carry the internal URL or paths outward: the real
exception goes to the private server log, the brain and client get
a generic message (a tool's own error text is sanitized, keeping
its meaning). Callers pass a timeout capped by the turn deadline,
so one tool call cannot outlive the turn.

Definitions depend only on the agent's configured tool names, so
successful answers are cached per (tools_url, allowed names) for
a short TTL instead of a network round-trip on every chat. The
TTL is the invalidation: a tools-service change shows up within
a minute, errors are never cached, and the internal-token check
still runs before the cache is consulted (fail closed).
"""
import copy
import json
import threading
import time

import errors
import tokens
from cancellation import CancelledError, cancellable_json_request

DEFAULT_CALL_TIMEOUT = 120
DEFINITIONS_TTL_SECONDS = 60

_definitions_cache = {}  # (tools_url, allowed tuple) -> (expires, tools)
_definitions_lock = threading.Lock()


def _call_json(url, headers, payload=None, timeout=DEFAULT_CALL_TIMEOUT,
               token=None):
    # Cancellable: a user stop closes this socket instead of
    # waiting out the tool timeout. The tool itself may still
    # finish server-side; its result is simply never read.
    status, data = cancellable_json_request(
        "GET" if payload is None else "POST", url, payload=payload,
        headers=headers, timeout=timeout, token=token)
    if status != 200:
        raise RuntimeError(f"tools service HTTP {status}")
    return data


def _tool_name(tool):
    """A definition's name, or None for any malformed shape.

    The tools service is trusted but not assumed well-formed:
    {"function": null} or {"function": "exec"} must filter out,
    not raise AttributeError and kill the whole turn.
    """
    if not isinstance(tool, dict):
        return None
    function = tool.get("function")
    if not isinstance(function, dict):
        return None
    name = function.get("name")
    return name if isinstance(name, str) else None


def definitions(config, allowed_names, timeout=10, token=None):
    """(tool definitions, error). Error is None on success.

    A silent [] made the brain claim it used tools it never had,
    so failure is reported and the caller tells the brain.
    An agent with no tools configured is not an error.
    """
    if not allowed_names:
        return [], None
    headers = tokens.internal_headers(config)
    if headers is None:
        return [], "internal token missing"
    tools_url = config["tools_url"].rstrip("/")
    cache_key = (tools_url, tuple(sorted(str(n) for n in allowed_names)))
    now = time.monotonic()
    with _definitions_lock:
        cached = _definitions_cache.get(cache_key)
        if cached and cached[0] > now:
            return copy.deepcopy(cached[1]), None
    try:
        result = _call_json(tools_url + "/tools",
                            headers, timeout=timeout, token=token)
        if not isinstance(result, dict):
            raise ValueError(f"not an object: {result!r:.200}")
        tools = result.get("tools", [])
        if not isinstance(tools, list):
            raise ValueError(f"tools is not a list: {tools!r:.200}")
        if "*" not in allowed_names:
            allowed = set(allowed_names)
            tools = [t for t in tools if _tool_name(t) in allowed]
    except CancelledError:
        raise
    except Exception as error:
        errors.log_private("tools definitions failed", error)
        return [], "tools service unavailable"
    with _definitions_lock:
        _definitions_cache[cache_key] = (
            time.monotonic() + DEFINITIONS_TTL_SECONDS,
            copy.deepcopy(tools))
    return tools, None


def clear_definitions_cache():
    with _definitions_lock:
        _definitions_cache.clear()


def call(config, agent_id, root, tool_name, arguments, root_token=None,
         timeout=DEFAULT_CALL_TIMEOUT, token=None, session_id=""):
    """Execute one tool through the tools service. Returns text.

    Root is honored only with a root token to forward; a bare
    root=True from the client is downgraded here as well. Timeout
    is the caller's deadline-capped value.
    """
    authorized_root = bool(root and root_token)
    headers = tokens.internal_headers(
        config, root=root_token if authorized_root else None)
    if headers is None:
        return "Tool error: internal token missing, call not sent"
    try:
        result = _call_json(config["tools_url"].rstrip("/") + "/call",
                            headers, {
                                "agent": agent_id,
                                "session": session_id,
                                "root": authorized_root,
                                "tool": tool_name,
                                "arguments": arguments,
                            }, timeout=timeout, token=token)
    except CancelledError:
        raise
    except Exception as error:
        errors.log_private(f"tool call {tool_name!r} failed", error)
        return "Tool error: tools service unavailable"
    if not isinstance(result, dict):
        errors.log_private(f"tool call {tool_name!r} invalid",
                           repr(result)[:200])
        return "Tool error: tools service unavailable"
    if result.get("ok"):
        output = result.get("result", "")
        return output if isinstance(output, str) else str(output)
    detail = errors.sanitize(result.get("error"))
    return f"Tool error: {detail}" if detail else "Tool error: unknown"
