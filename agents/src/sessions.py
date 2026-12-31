"""Chat history: list, search, rename, read and delete sessions.

A session is a closed sandbox folder,
agents/<id>/conversations/<session>/, holding chat.jsonl,
meta.json (custom title), attachments/ and files/. Deleting a
session deletes the whole folder. Title is the first user
message, trimmed, unless David renamed the chat. Only user and
assistant messages are returned to the interface.

Listing must stay cheap no matter how many chats exist, because
the interface polls it: a plain list reads no session content at
all. Titles come from a small in-memory index keyed by the
session and meta files' (mtime, size) — a renamed title comes
from meta, a default title is found by streaming only until the
first user message, and an unchanged file is not opened again.
Content is read only when a search query is present, streamed
line by line with an early exit on the first match, never loaded
whole just to build a haystack string.

Every conversation folder is listed, even one with no user
message yet or no chat.jsonl at all (hand-edited, or a turn that
failed before anything was written): otherwise such a sandbox
would be invisible in the interface and impossible to delete
from there. Its title falls back to the first assistant message,
then to a placeholder. Default and renamed titles share one cap,
MAX_TITLE_CHARS.
"""
import json
import os
import re
import shutil
import threading

import errors
import vector_memory
from workspace import (agent_home, conversation_dir, load_session,
                       read_conversation_meta, safe_session_id,
                       session_id_no_memory,
                       write_conversation_meta)


def _safe_id(value):
    # Same rule workspace.py enforces on load/append; "" if invalid.
    try:
        return safe_session_id(value)
    except ValueError:
        return ""


MAX_TITLE_CHARS = 80
MAX_SEARCH_CHARS = 100
EMPTY_SESSION_TITLE = "(שיחה ללא הודעות)"

# folder -> {session_id: (session_key, meta_key, title, renamed)}
# where a key is (mtime_ns, size) or None when the file is absent.
# Any append/rename changes a key, so stale titles cannot survive;
# entries for deleted sessions are pruned on the next list.
_title_index = {}
_title_index_lock = threading.Lock()


def _meta_path(folder, session_id):
    return os.path.join(folder, session_id, "meta.json")


def _chat_path(folder, session_id):
    return os.path.join(folder, session_id, "chat.jsonl")


def _stat_key(path):
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return (stat.st_mtime_ns, stat.st_size)


def _custom_title(folder, session_id):
    try:
        with open(_meta_path(folder, session_id), encoding="utf-8") as f:
            title = json.load(f).get("title", "")
    except (OSError, ValueError, AttributeError):
        return ""
    return clean_title(title)


def clean_title(value):
    """One-line title: no control chars, collapsed spaces, capped."""
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", str(value or ""))
    return " ".join(text.split())[:MAX_TITLE_CHARS].strip()


def _title_from_content(content):
    # Same cap and cleanup as a renamed title (clean_title), so
    # default and custom titles are one consistent length.
    return clean_title(str(content).strip().split("\n")[0])


def _default_title(messages):
    assistant_title = ""
    for message in messages:
        if message.get("role") == "user" and message.get("content"):
            return _title_from_content(message["content"])
        if not assistant_title and message.get("role") == "assistant" \
                and message.get("content"):
            assistant_title = _title_from_content(message["content"])
    return assistant_title


def _iter_messages(path):
    """Yield parsed session messages one line at a time.

    Same tolerance as workspace.load_session (corrupt lines
    skipped, non-string content coerced), but streamed, so the
    caller can stop at the first line it needs.
    """
    try:
        handle = open(path, encoding="utf-8")
    except OSError:
        return
    with handle:
        for line in handle:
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
            yield {"role": str(message["role"]), "content": content}


def _first_user_title(path):
    """Default title without reading past the first user message.

    A conversation with no user message (assistant-only, or
    hand-edited) falls back to its first assistant message, so
    it still lists with a meaningful title; the placeholder in
    list_sessions covers the fully empty case. Only the no-user
    path streams to end of file, and the title index caches it.
    """
    assistant_title = ""
    for message in _iter_messages(path):
        if message["role"] == "user" and message["content"]:
            return _title_from_content(message["content"])
        if not assistant_title and message["role"] == "assistant" \
                and message["content"]:
            assistant_title = _title_from_content(message["content"])
    return assistant_title


def _content_matches(path, needle):
    """True when needle is in any visible message; early exit."""
    for message in _iter_messages(path):
        if message["role"] in ("user", "assistant") and \
                needle in message["content"].casefold():
            return True
    return False


def _title_for(folder, session_id, session_key, meta_key):
    """(title, renamed) for one session, from the index if fresh."""
    with _title_index_lock:
        cached = _title_index.get(folder, {}).get(session_id)
    if cached and cached[0] == session_key and cached[1] == meta_key:
        return cached[2], cached[3]
    custom = _custom_title(folder, session_id) if meta_key else ""
    title = custom or _first_user_title(
        _chat_path(folder, session_id)) or EMPTY_SESSION_TITLE
    renamed = bool(custom)
    with _title_index_lock:
        _title_index.setdefault(folder, {})[session_id] = (
            session_key, meta_key, title, renamed)
    return title, renamed


def clear_title_index():
    """Drop every cached title (context reset on transition)."""
    with _title_index_lock:
        _title_index.clear()


def _index_forget(folder, session_id):
    with _title_index_lock:
        _title_index.get(folder, {}).pop(session_id, None)


def list_sessions(config, registry, agent_id, query=""):
    """Sessions newest first; query filters title and content.

    Matching is case-insensitive substring over the (custom or
    default) title and every visible message, so a word from the
    middle of a chat finds it, not only its first line. Without a
    query no session content is read (see module docstring).
    """
    definition = registry.get(agent_id)
    if not definition:
        return {"error": f"unknown agent: {agent_id}",
                "http_status": 404}
    needle = clean_title(query)[:MAX_SEARCH_CHARS].casefold()
    folder = os.path.realpath(
        os.path.join(agent_home(config, definition), "conversations"))
    sessions = []
    present = set()
    try:
        entries = list(os.scandir(folder))
    except OSError:
        entries = []
    for entry in entries:
        if not entry.is_dir():
            continue
        session_id = entry.name
        if not _safe_id(session_id):
            continue
        chat_file = _chat_path(folder, session_id)
        # No chat.jsonl (or no user message in it) still lists:
        # the folder exists, so the interface must be able to
        # show and delete it. mtime then comes from the folder.
        try:
            stat = os.stat(chat_file)
            session_key = (stat.st_mtime_ns, stat.st_size)
            mtime = stat.st_mtime
        except OSError:
            session_key = None
            try:
                mtime = entry.stat().st_mtime
            except OSError:
                continue  # vanished mid-listing
        present.add(session_id)
        meta_key = _stat_key(_meta_path(folder, session_id))
        title, renamed = _title_for(
            folder, session_id, session_key, meta_key)
        if needle and needle not in title.casefold() and \
                not _content_matches(chat_file, needle):
            continue
        meta = read_conversation_meta(
            os.path.dirname(folder), session_id) \
            if meta_key else {}
        sessions.append({
            "id": session_id, "title": title,
            "renamed": renamed, "mtime": mtime,
            "no_memory": bool(
                session_id_no_memory(session_id)
                or meta.get("no_memory") is True)})
    # Prune index entries whose session file is gone.
    with _title_index_lock:
        cached = _title_index.get(folder, {})
        for stale in [sid for sid in cached if sid not in present]:
            cached.pop(stale, None)
    sessions.sort(key=lambda s: s["mtime"], reverse=True)
    return {"sessions": sessions}


def rename_session(config, registry, agent_id, session_id, title):
    """Store a custom title in meta.json; empty clears it.

    The chat file itself is untouched. Write is atomic (temp
    file + rename) inside the conversation sandbox.
    """
    definition = registry.get(agent_id)
    if not definition:
        return {"error": f"unknown agent: {agent_id}",
                "http_status": 404}
    safe = _safe_id(session_id)
    if not safe or safe != str(session_id):
        return {"error": "invalid session id", "http_status": 400}
    if not isinstance(title, str):
        return {"error": "title must be text", "http_status": 400}
    home = agent_home(config, definition)
    folder = os.path.realpath(os.path.join(home, "conversations"))
    sandbox = conversation_dir(home, safe)
    session_path = os.path.join(sandbox, "chat.jsonl")
    # A listed conversation may have no chat.jsonl yet; renaming
    # it (meta.json in its folder) still works.
    if not os.path.isdir(sandbox):
        return {"error": "session not found", "http_status": 404}
    cleaned = clean_title(title)
    try:
        # Preserve other meta keys (no_memory marker): renaming
        # a test session must not un-exclude it from memory.
        meta = read_conversation_meta(home, safe)
        if cleaned:
            meta["title"] = cleaned
        else:
            meta.pop("title", None)
        write_conversation_meta(home, safe, meta)
    except OSError as error:
        errors.log_private(f"rename session {agent_id}/{safe} failed", error)
        return {"error": "rename failed", "http_status": 500}
    _index_forget(folder, safe)
    # The title just written is the answer; only a cleared title
    # needs the default, and that streams to the first user
    # message instead of loading the whole session again.
    errors.log_info(f"renamed session {agent_id}/{safe}")
    return {"renamed": True, "session": safe,
            "title": cleaned or _first_user_title(session_path)
            or EMPTY_SESSION_TITLE}


def delete_session(config, registry, agent_id, session_id):
    """Delete the whole conversation sandbox folder. Agent scoped."""
    definition = registry.get(agent_id)
    if not definition:
        return {"error": f"unknown agent: {agent_id}",
                "http_status": 404}
    safe = _safe_id(session_id)
    if not safe or safe != str(session_id):
        return {"error": "invalid session id", "http_status": 400}
    home = agent_home(config, definition)
    sandbox = conversation_dir(home, safe)
    if not os.path.isdir(sandbox):
        return {"error": "session not found", "deleted": False,
                "http_status": 404}
    try:
        shutil.rmtree(sandbox)
    except OSError as error:
        errors.log_private(f"delete session {agent_id}/{safe} failed", error)
        return {"error": "delete failed", "deleted": False,
                "http_status": 500}
    folder = os.path.realpath(os.path.join(home, "conversations"))
    _index_forget(folder, safe)
    # Auto memories from this conversation die with it; manual
    # and memory.md memories stay (David put them there).
    vector_memory.delete_session_memories(config, agent_id, safe)
    errors.log_info(f"deleted session {agent_id}/{safe}")
    return {"deleted": True, "session": safe,
            "attachments_deleted": True, "sandbox_deleted": True}


def read_session(config, registry, agent_id, session_id):
    definition = registry.get(agent_id)
    if not definition:
        return {"error": f"unknown agent: {agent_id}",
                "http_status": 404}
    safe = _safe_id(session_id)
    # Same check as rename/delete: an id that had to be rewritten
    # to be safe ("a b", "ab/c") is invalid input, 400 — never let
    # it reach load_session, where it would raise as a 500.
    if not safe or safe != str(session_id):
        return {"error": "invalid session id", "http_status": 400}
    messages = load_session(agent_home(config, definition), safe)
    visible = [
        {"role": m["role"], "content": str(m.get("content", ""))}
        for m in messages if m.get("role") in ("user", "assistant")
    ]
    meta = read_conversation_meta(
        agent_home(config, definition), safe)
    return {"session": safe, "messages": visible,
            "no_memory": bool(session_id_no_memory(safe)
                              or meta.get("no_memory") is True)}
