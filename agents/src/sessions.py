"""Chat history: list, search, rename, read and delete sessions.

Sessions are jsonl files in the agent workspace, one per chat.
Title is the first user message, trimmed, unless the user renamed
the chat: then the title lives in a sibling <id>.meta.json file
and wins. Only user and assistant messages are returned to the
interface, tool traffic stays inside.

Listing must stay cheap no matter how many chats exist, because
the interface polls it: a plain list reads no session content at
all. Titles come from a small in-memory index keyed by the
session and meta files' (mtime, size) — a renamed title comes
from meta, a default title is found by streaming only until the
first user message, and an unchanged file is not opened again.
Content is read only when a search query is present, streamed
line by line with an early exit on the first match, never loaded
whole just to build a haystack string.
"""
import json
import os
import re
import shutil
import tempfile
import threading

import errors
import attachments as attachments_lib
from workspace import load_session, safe_session_id, workspace_of


def _safe_id(value):
    # Same rule workspace.py enforces on load/append; "" if invalid.
    try:
        return safe_session_id(value)
    except ValueError:
        return ""


MAX_TITLE_CHARS = 80
MAX_SEARCH_CHARS = 100

# folder -> {session_id: (session_key, meta_key, title, renamed)}
# where a key is (mtime_ns, size) or None when the file is absent.
# Any append/rename changes a key, so stale titles cannot survive;
# entries for deleted sessions are pruned on the next list.
_title_index = {}
_title_index_lock = threading.Lock()


def _meta_path(folder, session_id):
    return os.path.join(folder, session_id + ".meta.json")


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
    return str(content).strip().split("\n")[0][:60]


def _default_title(messages):
    for message in messages:
        if message.get("role") == "user" and message.get("content"):
            return _title_from_content(message["content"])
    return ""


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
    """Default title without reading past the first user message."""
    for message in _iter_messages(path):
        if message["role"] == "user" and message["content"]:
            return _title_from_content(message["content"])
    return ""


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
        os.path.join(folder, session_id + ".jsonl"))
    renamed = bool(custom)
    with _title_index_lock:
        _title_index.setdefault(folder, {})[session_id] = (
            session_key, meta_key, title, renamed)
    return title, renamed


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
        os.path.join(workspace_of(config, definition), "sessions"))
    sessions = []
    present = set()
    try:
        entries = list(os.scandir(folder))
    except OSError:
        entries = []
    for entry in entries:
        if not entry.name.endswith(".jsonl"):
            continue
        session_id = entry.name[:-6]
        if not _safe_id(session_id):
            continue
        try:
            stat = entry.stat()
        except OSError:
            continue  # vanished between scandir and stat
        present.add(session_id)
        session_key = (stat.st_mtime_ns, stat.st_size)
        meta_key = _stat_key(_meta_path(folder, session_id))
        title, renamed = _title_for(
            folder, session_id, session_key, meta_key)
        if not title:
            continue
        if needle and needle not in title.casefold() and \
                not _content_matches(entry.path, needle):
            continue
        sessions.append({"id": session_id, "title": title,
                         "renamed": renamed, "mtime": stat.st_mtime})
    # Prune index entries whose session file is gone.
    with _title_index_lock:
        cached = _title_index.get(folder, {})
        for stale in [sid for sid in cached if sid not in present]:
            cached.pop(stale, None)
    sessions.sort(key=lambda s: s["mtime"], reverse=True)
    return {"sessions": sessions}


def rename_session(config, registry, agent_id, session_id, title):
    """Store a custom title in <id>.meta.json; empty clears it.

    The session file itself is untouched, so renaming never risks
    the chat content. Write is atomic (temp file + rename) inside
    the sessions folder, agent scoped like delete.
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
    folder = os.path.realpath(
        os.path.join(workspace_of(config, definition), "sessions"))
    session_path = os.path.realpath(os.path.join(folder, safe + ".jsonl"))
    meta_path = os.path.realpath(_meta_path(folder, safe))
    if os.path.dirname(session_path) != folder or \
            os.path.dirname(meta_path) != folder:
        return {"error": "invalid session path", "http_status": 400}
    if not os.path.isfile(session_path):
        return {"error": "session not found", "http_status": 404}
    cleaned = clean_title(title)
    try:
        if not cleaned:
            try:
                os.remove(meta_path)
            except FileNotFoundError:
                pass
        else:
            fd, tmp = tempfile.mkstemp(dir=folder, suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump({"title": cleaned}, f, ensure_ascii=False)
                os.replace(tmp, meta_path)
            except BaseException:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                raise
    except OSError as error:
        errors.log_private(f"rename session {agent_id}/{safe} failed", error)
        return {"error": "rename failed", "http_status": 500}
    _index_forget(folder, safe)
    # The title just written is the answer; only a cleared title
    # needs the default, and that streams to the first user
    # message instead of loading the whole session again.
    errors.log_info(f"renamed session {agent_id}/{safe}")
    return {"renamed": True, "session": safe,
            "title": cleaned or _first_user_title(session_path)}


def delete_session(config, registry, agent_id, session_id):
    """Delete one session file from disk. Agent scoped, sessions dir only."""
    definition = registry.get(agent_id)
    if not definition:
        return {"error": f"unknown agent: {agent_id}",
                "http_status": 404}
    safe = _safe_id(session_id)
    if not safe or safe != str(session_id):
        return {"error": "invalid session id", "http_status": 400}
    workspace = workspace_of(config, definition)
    folder = os.path.realpath(os.path.join(workspace, "sessions"))
    path = os.path.realpath(os.path.join(folder, safe + ".jsonl"))
    if os.path.dirname(path) != folder:
        return {"error": "invalid session path", "http_status": 400}
    session_existed = True
    try:
        os.remove(_meta_path(folder, safe))
    except OSError:
        pass
    try:
        os.remove(path)
    except FileNotFoundError:
        # No session file (brain never answered), but attachments
        # may still sit in the conversation sandbox: clean those.
        session_existed = False
    except OSError as error:
        # Real error (with path) to the private log only.
        errors.log_private(f"delete session {agent_id}/{safe} failed", error)
        return {"error": "delete failed", "deleted": False,
                "http_status": 500}
    _index_forget(folder, safe)
    # Attachments live in the conversation sandbox; they go with it.
    attachments_deleted = False
    try:
        conv_folder = attachments_lib.conversation_dir(
            config, workspace, agent_id, safe)
        base = os.path.realpath(config.get("conversations_dir") or
                                os.path.dirname(os.path.dirname(conv_folder)))
        real = os.path.realpath(conv_folder)
        if real.startswith(base + os.sep) and os.path.isdir(real):
            shutil.rmtree(real)
            attachments_deleted = True
    except OSError as error:
        errors.log_private(
            f"delete attachments {agent_id}/{safe} failed", error)
    if not session_existed and not attachments_deleted:
        return {"error": "session not found", "deleted": False,
                "http_status": 404}
    errors.log_info(f"deleted session {agent_id}/{safe}")
    return {"deleted": True, "session": safe,
            "attachments_deleted": attachments_deleted}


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
    messages = load_session(workspace_of(config, definition), safe)
    visible = [
        {"role": m["role"], "content": str(m.get("content", ""))}
        for m in messages if m.get("role") in ("user", "assistant")
    ]
    return {"session": safe, "messages": visible}
