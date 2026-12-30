"""Chat history: list sessions and read one session's messages.

Sessions are jsonl files in the agent workspace, one per chat.
Title is the first user message, trimmed. Only user and assistant
messages are returned to the interface, tool traffic stays inside.
"""
import os

from chat import workspace_of
from workspace import load_session


def _safe_id(value):
    return "".join(c for c in str(value) if c.isalnum() or c in "-_")


def list_sessions(config, registry, agent_id):
    definition = registry.get(agent_id)
    if not definition:
        return {"error": f"unknown agent: {agent_id}"}
    folder = os.path.join(workspace_of(config, definition), "sessions")
    sessions = []
    try:
        names = os.listdir(folder)
    except OSError:
        names = []
    for name in names:
        if not name.endswith(".jsonl"):
            continue
        session_id = name[:-6]
        messages = load_session(workspace_of(config, definition), session_id)
        title = ""
        for message in messages:
            if message.get("role") == "user" and message.get("content"):
                title = str(message["content"]).strip().split("\n")[0][:60]
                break
        if not title:
            continue
        mtime = os.path.getmtime(os.path.join(folder, name))
        sessions.append({"id": session_id, "title": title, "mtime": mtime})
    sessions.sort(key=lambda s: s["mtime"], reverse=True)
    return {"sessions": sessions}


def delete_session(config, registry, agent_id, session_id):
    """Delete one session file from disk. Agent scoped, sessions dir only."""
    definition = registry.get(agent_id)
    if not definition:
        return {"error": f"unknown agent: {agent_id}"}
    safe = _safe_id(session_id)
    if not safe or safe != str(session_id):
        return {"error": "invalid session id"}
    folder = os.path.realpath(
        os.path.join(workspace_of(config, definition), "sessions"))
    path = os.path.realpath(os.path.join(folder, safe + ".jsonl"))
    if os.path.dirname(path) != folder:
        return {"error": "invalid session path"}
    try:
        os.remove(path)
    except FileNotFoundError:
        return {"error": "session not found", "deleted": False}
    except OSError as error:
        return {"error": f"delete failed: {error}", "deleted": False}
    print(f"deleted session {agent_id}/{safe}", flush=True)
    return {"deleted": True, "session": safe}


def read_session(config, registry, agent_id, session_id):
    definition = registry.get(agent_id)
    if not definition:
        return {"error": f"unknown agent: {agent_id}"}
    messages = load_session(workspace_of(config, definition),
                            _safe_id(session_id))
    visible = [
        {"role": m["role"], "content": str(m.get("content", ""))}
        for m in messages if m.get("role") in ("user", "assistant")
    ]
    return {"session": session_id, "messages": visible}
