"""Agent hierarchy on disk, one closed tree per agent.

  agents/<id>/
    agent.json        id, name, root_capable, tool_profile, temperature,
                      read_scope (permissions; a key here wins
                      over the config/system.json seed, a missing
                      key falls back to it -- see registry.py)
    personality.md    who this agent is, its role instructions
    memory.md         long-term memory, approved by David only
    conversations/<session>/
      chat.jsonl      this conversation only
      meta.json       custom title and/or no_memory marker
      attachments/    files David attached in this conversation
      files/          files the agent wrote in this conversation
    workspace/        this agent's own work area, across its chats

A conversation is a closed sandbox: its history, attachments and
written files live in its folder, deleting the conversation
deletes the whole folder, and nothing crosses into another
conversation except memory.md entries David approved. The brain
is interchangeable and never named here; the agent rebuilds its
prompt from these files on every turn, so there is no model-side
memory to carry over between conversations, agents or engines.

Session and agent ids are validated at the path-building layer:
letters, digits, "-" and "_" only. Anything else is rejected,
never silently rewritten, so a chat can never write outside its
own folder.
"""
import json
import os
import re
import tempfile

# David's rule (2026-12-31): when Noa talks to / tests the brain,
# those test conversations must never enter automatic memory.
# A session is excluded when its id starts test-/internal- (or
# test_/internal_/bare test/internal), when a chat request sets
# no_memory: true, or when meta.json already carries the marker
# (sticky: later turns in the same session stay excluded even
# without the flag).
_NO_MEMORY_PREFIX = re.compile(r"^(test|internal)([-_]|$)", re.I)


def session_id_no_memory(session_id):
    return bool(_NO_MEMORY_PREFIX.match(str(session_id or "")))


def safe_id(value, kind="session"):
    """Return the id if it is safe as a folder name, else raise."""
    value = str(value)
    safe = "".join(c for c in value if c.isalnum() or c in "-_")
    if not safe or safe != value:
        raise ValueError(f"invalid {kind} id: {value!r}")
    return safe


def safe_session_id(session_id):
    return safe_id(session_id, "session")


def agent_home(config, definition):
    """The agent's own folder: home_dir, else agents_dir/<id>."""
    if definition.get("home_dir"):
        return definition["home_dir"]
    if definition.get("memory_dir"):  # legacy config name
        return definition["memory_dir"]
    agents_dir = (config or {}).get("agents_dir")
    if not agents_dir:
        raise ValueError(
            f"agent {definition.get('id')}: no home_dir/agents_dir")
    return os.path.join(agents_dir, safe_id(definition["id"], "agent"))


# Old name kept for callers that still say workspace.
def workspace_of(config, definition):
    return agent_home(config, definition)


def conversation_dir(home, session_id):
    """Closed sandbox folder of one conversation, inside the agent."""
    safe = safe_session_id(session_id)
    base = os.path.realpath(os.path.join(home, "conversations"))
    path = os.path.realpath(os.path.join(base, safe))
    if os.path.dirname(path) != base:
        raise ValueError(f"invalid session id: {session_id!r}")
    return path


def chat_path(home, session_id):
    return os.path.join(conversation_dir(home, session_id), "chat.jsonl")


def ensure_agent(home, definition=None):
    """Create the hierarchy for one agent; never overwrite content."""
    os.makedirs(os.path.join(home, "conversations"), exist_ok=True)
    os.makedirs(os.path.join(home, "workspace"), exist_ok=True)
    definition = definition or {}
    seeds = {
        "personality.md": definition.get("personality") or "",
        "memory.md": "# זיכרון מאושר\n\n",
    }
    for name, seed in seeds.items():
        path = os.path.join(home, name)
        if not os.path.exists(path):
            with open(path, "w", encoding="utf-8") as f:
                f.write(seed)
    meta_path = os.path.join(home, "agent.json")
    if definition.get("id") and not os.path.exists(meta_path):
        meta = {
            "id": definition["id"],
            "name": definition.get("name", definition["id"]),
            "root_capable": bool(definition.get("root_capable")),
            "tool_profile": definition.get("tool_profile",
                                           "standard"),
            "read_scope": definition.get("read_scope", "sandbox"),
            "temperature": definition.get("temperature"),
        }
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
            f.write("\n")
    return home


def ensure_conversation(home, session_id):
    folder = conversation_dir(home, session_id)
    attachments = os.path.join(folder, "attachments")
    files = os.path.join(folder, "files")
    # Fast path: both exist (the normal case after the first
    # turn), skip the makedirs syscalls.
    if os.path.isdir(attachments) and os.path.isdir(files):
        return folder
    os.makedirs(attachments, exist_ok=True)
    os.makedirs(files, exist_ok=True)
    return folder


# Old name kept: ensuring an agent used to be ensure_workspace.
def ensure_workspace(home, definition=None):
    return ensure_agent(home, definition)


def read_conversation_meta(home, session_id):
    """meta.json as a dict; {} when absent/corrupt."""
    path = os.path.join(conversation_dir(home, session_id),
                        "meta.json")
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_conversation_meta(home, session_id, meta):
    """Atomic meta.json write; empty meta removes the file."""
    folder = conversation_dir(home, session_id)
    path = os.path.join(folder, "meta.json")
    if not meta:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        return
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def session_no_memory(home, session_id, requested=False):
    """True when this session is excluded from automatic memory.

    requested (no_memory: true on the chat request) or a
    test-/internal- id marks the session permanently in
    meta.json, preserving any custom title.
    """
    if session_id_no_memory(session_id):
        excluded = True
    elif requested:
        excluded = True
    else:
        return read_conversation_meta(
            home, session_id).get("no_memory") is True
    try:
        meta = read_conversation_meta(home, session_id)
        if meta.get("no_memory") is not True:
            meta["no_memory"] = True
            write_conversation_meta(home, session_id, meta)
    except OSError:
        pass  # prefix/flag still excludes this turn
    return excluded


def load_session(home, session_id):
    """Read one conversation, skipping corrupt lines.

    A torn last line or a hand-edited file must not kill the
    chat: bad JSON, non-object lines and lines without a role
    are skipped, non-string content is coerced.
    """
    path = chat_path(home, session_id)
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


def append_session(home, session_id, message):
    # Fast path first: the conversation folder normally exists
    # (chat() ensured it), so appends do not pay ensure_conversation
    # on every message. Only a missing folder creates it, then
    # the append retries once.
    path = chat_path(home, session_id)
    line = json.dumps(message, ensure_ascii=False) + "\n"
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(line)
    except FileNotFoundError:
        ensure_conversation(home, session_id)
        with open(path, "a", encoding="utf-8") as f:
            f.write(line)
