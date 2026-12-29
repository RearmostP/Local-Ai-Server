"""Talk to the tools service.

The agent has no direct file or shell access. It asks the tools
service, which checks permissions and executes. Tool definitions
come from the tools service, filtered by what the agent may use.
"""
import json
import urllib.request


def _call_json(url, payload=None, timeout=120):
    if payload is None:
        request = urllib.request.Request(url)
    else:
        request = urllib.request.Request(
            url, data=json.dumps(payload, ensure_ascii=False).encode(),
            headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read() or b"{}")


def definitions(config, allowed_names):
    """Tool definitions for this agent, or [] if tools are unreachable."""
    try:
        result = _call_json(config["tools_url"].rstrip("/") + "/tools", timeout=10)
    except Exception:
        return []
    tools = result.get("tools", [])
    if not allowed_names or "*" in allowed_names:
        return tools
    return [t for t in tools if t["function"]["name"] in allowed_names]


def call(config, agent_id, root, tool_name, arguments):
    """Execute one tool through the tools service. Returns text."""
    try:
        result = _call_json(config["tools_url"].rstrip("/") + "/call", {
            "agent": agent_id, "root": bool(root),
            "tool": tool_name, "arguments": arguments,
        })
    except Exception as error:
        return f"Tool error: tools service unreachable: {error}"
    if result.get("ok"):
        return result.get("result", "")
    return f"Tool error: {result.get('error', 'unknown')}"
