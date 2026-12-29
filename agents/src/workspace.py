"""Agent workspace: one directory per agent, Markdown state.

  <workspace>/
    SOUL.md            personality
    USER.md            user profile
    memory/MEMORY.md   long-term memory
    sessions/          one file per chat session

Durable state is plain Markdown the owner can read and take
anywhere, no database and no subscription.
"""
import json
import os


def ensure_workspace(workspace):
    os.makedirs(os.path.join(workspace, "memory"), exist_ok=True)
    os.makedirs(os.path.join(workspace, "sessions"), exist_ok=True)
    for relative in ("SOUL.md", "USER.md", os.path.join("memory", "MEMORY.md")):
        path = os.path.join(workspace, relative)
        if not os.path.exists(path):
            with open(path, "w", encoding="utf-8") as f:
                f.write("")
    return workspace


def load_session(workspace, session_id):
    path = os.path.join(workspace, "sessions", f"{session_id}.jsonl")
    messages = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    messages.append(json.loads(line))
    except OSError:
        pass
    return messages


def append_session(workspace, session_id, message):
    ensure_workspace(workspace)
    path = os.path.join(workspace, "sessions", f"{session_id}.jsonl")
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(message, ensure_ascii=False) + "\n")
