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
"""
import json
import urllib.request

import errors
import tokens

DEFAULT_CALL_TIMEOUT = 120


def _call_json(url, headers, payload=None, timeout=DEFAULT_CALL_TIMEOUT):
    headers = dict(headers)
    if payload is None:
        request = urllib.request.Request(url, headers=headers)
    else:
        headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            url, data=json.dumps(payload, ensure_ascii=False).encode(),
            headers=headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read() or b"{}")


def definitions(config, allowed_names, timeout=10):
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
    try:
        result = _call_json(config["tools_url"].rstrip("/") + "/tools",
                            headers, timeout=timeout)
    except Exception as error:
        errors.log_private("tools definitions failed", error)
        return [], "tools service unavailable"
    if not isinstance(result, dict):
        errors.log_private("tools definitions invalid", repr(result)[:200])
        return [], "tools service unavailable"
    tools = result.get("tools", [])
    if "*" in allowed_names:
        return tools, None
    return ([t for t in tools
             if isinstance(t, dict)
             and t.get("function", {}).get("name") in allowed_names],
            None)


def call(config, agent_id, root, tool_name, arguments, root_token=None,
         timeout=DEFAULT_CALL_TIMEOUT):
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
                                "root": authorized_root,
                                "tool": tool_name,
                                "arguments": arguments,
                            }, timeout=timeout)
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
