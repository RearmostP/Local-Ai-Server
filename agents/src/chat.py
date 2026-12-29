"""Chat through an agent.

The agent builds the prompt from its hierarchy, sends it to the
brain through the model manager, saves both sides to the session,
and returns the reply. Nobody talks to the brain directly.
"""
import json
import os
import urllib.request

from prompt import build_prompt
from workspace import append_session, ensure_workspace, load_session


def workspace_of(config, definition):
    if definition.get("memory_dir"):
        return definition["memory_dir"]
    return os.path.join(config["agents_dir"], definition["id"])


def chat(config, registry, agent_id, session_id, text, root=False):
    # Root is a per-chat switch from the interface. It is recorded
    # and returned, but it is not operating system root access,
    # and it does not change tools yet.
    definition = registry.get(agent_id)
    if not definition:
        return {"error": f"unknown agent: {agent_id}"}

    workspace = ensure_workspace(workspace_of(config, definition))
    append_session(workspace, session_id, {"role": "user", "content": text})
    session = load_session(workspace, session_id)
    built = build_prompt(workspace, session)

    brain_url = config["model_manager_url"].rstrip("/") + "/chat"
    payload = json.dumps({
        "model": definition.get("model"),
        "messages": built["messages"],
        "tools": definition.get("tools", []),
    }).encode()
    request = urllib.request.Request(
        brain_url, data=payload,
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            result = json.loads(response.read())
    except Exception as error:
        return {"error": f"brain unreachable: {error}", "layers": built["layers"]}

    reply = result.get("content", "")
    append_session(workspace, session_id, {"role": "assistant", "content": reply})
    return {"agent": agent_id, "reply": reply, "layers": built["layers"],
            "root": root}
