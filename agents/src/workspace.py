"""Agent workspace: one directory per agent, Markdown state.

  <workspace>/
    SOUL.md            personality
    USER.md            user profile
    memory/MEMORY.md   long-term memory
    sessions/          one file per chat session

Durable state is plain Markdown the owner can read and take
anywhere, no database and no subscription.

Session ids are validated here, at the path-building layer, with
the same safe rule sessions.py uses: letters, digits, "-" and "_"
only. Anything else ("/", "..", spaces, empty) is rejected, never
silently rewritten, so a chat can never write outside sessions/.
"""
import json
import os


def workspace_of(config, definition):
    """The agent's workspace dir: its memory_dir, else agents_dir/<id>.

    Raises ValueError when neither is configured, instead of
    building a path out of None and failing somewhere stranger.
    """
    if definition.get("memory_dir"):
        return definition["memory_dir"]
    agents_dir = (config or {}).get("agents_dir")
    if not agents_dir:
        raise ValueError(
            f"agent {definition.get('id')}: no memory_dir/agents_dir")
    return os.path.join(agents_dir, definition["id"])


def safe_session_id(session_id):
    """Return the id if it is safe as a file name, else raise."""
    value = str(session_id)
    safe = "".join(c for c in value if c.isalnum() or c in "-_")
    if not safe or safe != value:
        raise ValueError(f"invalid session id: {session_id!r}")
    return safe


def _session_path(workspace, session_id):
    safe = safe_session_id(session_id)
    folder = os.path.realpath(os.path.join(workspace, "sessions"))
    path = os.path.realpath(os.path.join(folder, safe + ".jsonl"))
    if os.path.dirname(path) != folder:
        raise ValueError(f"invalid session id: {session_id!r}")
    return path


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
    """Read a session, skipping corrupt lines instead of dying.

    A torn last line (crash mid-append) or a hand-edited file must
    not kill the whole chat: bad JSON, non-object lines and lines
    without a role are skipped, non-string content is coerced.
    """
    path = _session_path(workspace, session_id)
    messages = []
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.readlines()
    except OSError:
        return messages
    for line in lines:
        if not line.strip():
            continue
        try:
            message = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        if not isinstance(message, dict) or not message.get("role"):
            continue
        content = message.get("content", "")
        if content is None:
            content = ""
        elif not isinstance(content, str):
            content = json.dumps(content, ensure_ascii=False)
        messages.append({"role": str(message["role"]), "content": content})
    return messages


def append_session(workspace, session_id, message):
    path = _session_path(workspace, session_id)
    line = json.dumps(message, ensure_ascii=False) + "\n"
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(line)
    except FileNotFoundError:
        # First append into a fresh workspace (or sessions/ was
        # removed): create the layout once and retry, instead of
        # ensure_workspace's makedirs/exists on every append.
        ensure_workspace(workspace)
        with open(path, "a", encoding="utf-8") as f:
            f.write(line)
