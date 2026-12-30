"""Chat history: list sessions and read one session's messages.

Sessions are jsonl files in the agent workspace, one per chat.
Title is the first user message, trimmed. Only user and assistant
messages are returned to the interface, tool traffic stays inside.
"""
import os

import errors
from chat import workspace_of
from workspace import load_session, safe_session_id


def _safe_id(value):
    # Same rule workspace.py enforces on load/append; "" if invalid.
    try:
        return safe_session_id(value)
    except ValueError:
        return ""


def list_sessions(config, registry, agent_id):
    definition = registry.get(agent_id)
    if not definition:
        return {"error": f"unknown agent: {agent_id}",
                "http_status": 404}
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
        if not _safe_id(session_id):
            continue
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
        return {"error": f"unknown agent: {agent_id}",
                "http_status": 404}
    safe = _safe_id(session_id)
    if not safe or safe != str(session_id):
        return {"error": "invalid session id", "http_status": 400}
    folder = os.path.realpath(
        os.path.join(workspace_of(config, definition), "sessions"))
    path = os.path.realpath(os.path.join(folder, safe + ".jsonl"))
    if os.path.dirname(path) != folder:
        return {"error": "invalid session path", "http_status": 400}
    try:
        os.remove(path)
    except FileNotFoundError:
        return {"error": "session not found", "deleted": False,
                "http_status": 404}
    except OSError as error:
        # Real error (with path) to the private log only.
        errors.log_private(f"delete session {agent_id}/{safe} failed", error)
        return {"error": "delete failed", "deleted": False,
                "http_status": 500}
    print(f"deleted session {agent_id}/{safe}", flush=True)
    return {"deleted": True, "session": safe}


def read_session(config, registry, agent_id, session_id):
    definition = registry.get(agent_id)
    if not definition:
        return {"error": f"unknown agent: {agent_id}",
                "http_status": 404}
    safe = _safe_id(session_id)
    if not safe:
        return {"error": "invalid session id", "http_status": 400}
    messages = load_session(workspace_of(config, definition), safe)
    visible = [
        {"role": m["role"], "content": str(m.get("content", ""))}
        for m in messages if m.get("role") in ("user", "assistant")
    ]
    return {"session": session_id, "messages": visible}
