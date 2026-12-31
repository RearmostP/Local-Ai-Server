"""Automatic vector memory: Qdrant beside the system, CPU embeddings.

David chose automatic memory (2026-12-31), like the big labs:
after a chat turn the brain extracts durable facts in the
background, they are stored without approval, and David can see,
edit and delete every one in Settings -> Memory. The approved
memory.md path stays as it was; its entries are imported here
once (source "memory.md") so retrieval finds them too.

Shape:
  Qdrant (Docker, 127.0.0.1 only, persistent volume) holds one
  collection, one point per fact. Payload: agent, text, source
  ("auto" / "manual" / "memory.md"), source_session, date.
  Embedding is sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2 via fastembed
  (ONNX, CPU only, 384 dims, ~450MB model cached under
  data/memory/models). No GPU: Basalt keeps the whole card.
  e5 models need "query: " / "passage: " prefixes; they are
  added here for those, never stored in the fact text. (The
  first pick, multilingual-e5-small, is not in fastembed's
  supported list -- live log proved it -- so the default is
  paraphrase-multilingual-MiniLM-L12-v2, also 384 dims.)

Privacy decisions (documented, David can flip them in the UI):
  - Memories are per agent. One agent never retrieves another's.
  - Automatic extraction is on globally and per agent, both
    toggleable. Readonly agents default off (a reviewer's
    findings are not personal facts).
  - Deleting a conversation deletes the auto memories that came
    from it. Manual and memory.md memories survive, because
    David put them there on purpose. Deleting an agent deletes
    all of its memories.
  - Retrieval excludes memories from the current conversation:
    that history is already in the prompt.
  - Test/internal sessions never enter memory (David,
    2026-12-31): no_memory: true on the chat request, a
    test-/internal- session id, or the sticky meta.json marker
    excludes both extraction and retrieval. Live verification
    of recall itself uses a temporary agent, deleted after, so
    no test fact pollutes a real agent.

Failure mode is soft: Qdrant down, fastembed missing or the
model not downloaded yet -> chat works exactly as before, with
memory.md only, and the list endpoint reports enabled: false.
Nothing here ever blocks or fails a chat turn: retrieval has a
short timeout, extraction runs in a debounced background thread
after the reply is already saved.
"""
import hashlib
import math
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone

import errors
from workspace import session_id_no_memory

COLLECTION = "agent_memory"
DIM = 384
DEFAULT_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
# Thresholds calibrated live on the MiniLM model in Hebrew
# (2026-12-31): related question/fact 0.57-0.59, hard paraphrase
# 0.31, unrelated -0.01, near-duplicate fact 0.87-0.90, same
# topic changed value 0.41 (too low to auto-replace safely).
DEDUP_SCORE = 0.85
UPDATE_SCORE = 0.80
RETRIEVE_MIN_SCORE = 0.35
RETRIEVE_LIMIT = 5
MAX_FACT_CHARS = 500
MAX_FACTS_PER_TURN = 5
EXTRACT_DEBOUNCE_SECONDS = 15
EXTRACT_MIN_USER_CHARS = 12

EXTRACT_INSTRUCTION = (
    "You extract durable long-term memories from one chat turn "
    "for a personal AI agent. Return ONLY a JSON array of short "
    "fact strings in the user's language (Hebrew when the user "
    "writes Hebrew), each a standalone fact about the user: "
    "identity, preferences, decisions, plans, possessions, "
    "people, ongoing projects. Examples: \"הכלבה של המשתמש "
    "אוהבת ים\", \"המשתמש מעדיף תשובות קצרות\". "
    "Skip: questions, one-off tasks, code details, anything the "
    "assistant said that the user did not confirm, secrets, "
    "passwords, tokens. If nothing durable, return []. "
    "At most 5 facts. No commentary, only the JSON array."
)


def _settings(config):
    raw = config.get("vector_memory") or {}
    if not isinstance(raw, dict):
        raw = {}
    return {
        "enabled": raw.get("enabled", True) is not False,
        "qdrant_url": str(raw.get(
            "qdrant_url", "http://127.0.0.1:6333")).rstrip("/"),
        "model": str(raw.get("model") or DEFAULT_MODEL),
        "retrieve_limit": raw.get("retrieve_limit", RETRIEVE_LIMIT),
        "min_score": raw.get("min_score", RETRIEVE_MIN_SCORE),
    }


def _data_dir(config):
    paths = config.get("_paths") or {}
    root = config.get("_root_dir") or "."
    base = paths.get("data") or os.path.join(root, "data")
    return os.path.join(base, "memory")


# -- global toggle, persisted outside config so the UI can flip
#    it without rewriting system.json ---------------------------

def global_auto(config):
    try:
        with open(os.path.join(_data_dir(config), "settings.json"),
                  encoding="utf-8") as f:
            data = json.load(f)
        return data.get("auto", True) is not False
    except (OSError, ValueError):
        return True


def set_global_auto(config, auto):
    folder = _data_dir(config)
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, "settings.json")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"auto": bool(auto)}, f)
    os.replace(tmp, path)
    return bool(auto)


def agent_auto(definition):
    """Per-agent switch; readonly agents default off."""
    value = definition.get("memory_auto")
    if isinstance(value, bool):
        return value
    return definition.get("tool_profile") != "readonly"


# -- embedding: lazy, one model per process, CPU only -----------

_embedder = None
_embedder_lock = threading.Lock()
_embedder_failed = False


def _get_embedder(config):
    global _embedder, _embedder_failed
    if _embedder is not None or _embedder_failed:
        return _embedder
    with _embedder_lock:
        if _embedder is not None or _embedder_failed:
            return _embedder
        try:
            from fastembed import TextEmbedding
            cache = os.path.join(_data_dir(config), "models")
            os.makedirs(cache, exist_ok=True)
            _embedder = TextEmbedding(
                model_name=_settings(config)["model"],
                cache_dir=cache, threads=4)
            errors.log_info("vector memory embedder loaded")
        except Exception as error:
            _embedder_failed = True
            errors.log_private("embedder load failed", error)
    return _embedder


def embed(config, text, kind):
    """One normalized vector, or None when embedding is unavailable.

    kind is "query" or "passage" (e5 prefixes).
    """
    model = _get_embedder(config)
    if model is None:
        return None
    try:
        prefix = f"{kind}: " if "e5" in _settings(config)["model"] \
            else ""
        with _embedder_lock:
            vectors = list(model.embed([prefix + text]))
        vector = [float(v) for v in vectors[0]]
        # Not every fastembed model returns unit vectors
        # (MiniLM does not); Qdrant cosine + our score
        # thresholds assume normalized.
        norm = math.sqrt(sum(v * v for v in vector))
        return [v / norm for v in vector] if norm else None
    except Exception as error:
        errors.log_private("embed failed", error)
        return None


# -- Qdrant REST, localhost only --------------------------------

def _qdrant(config, method, path, payload=None, timeout=5):
    url = _settings(config)["qdrant_url"] + path
    data = (json.dumps(payload).encode()
            if payload is not None else None)
    request = urllib.request.Request(
        url, data=data, method=method,
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as resp:
        body = resp.read()
    return json.loads(body) if body else {}


_collection_ready = False
_collection_lock = threading.Lock()


def ensure_collection(config):
    """Create the collection + payload indexes once. Soft-fail."""
    global _collection_ready
    if _collection_ready:
        return True
    with _collection_lock:
        if _collection_ready:
            return True
        try:
            try:
                _qdrant(config, "GET", f"/collections/{COLLECTION}")
            except urllib.error.HTTPError as error:
                if error.code != 404:
                    raise
                _qdrant(config, "PUT", f"/collections/{COLLECTION}", {
                    "vectors": {"size": DIM, "distance": "Cosine"}})
            for field in ("agent", "source_session", "source"):
                try:
                    _qdrant(
                        config, "PUT",
                        f"/collections/{COLLECTION}/index",
                        {"field_name": field,
                         "field_schema": "keyword"})
                except Exception:
                    pass  # index exists already
            _collection_ready = True
            return True
        except Exception as error:
            errors.log_private("qdrant unavailable", error)
            return False


def available(config):
    if not _settings(config)["enabled"]:
        return False
    return ensure_collection(config)


def _point_id(agent_id, text, source_session):
    digest = hashlib.sha256(
        f"{agent_id}\0{source_session}\0{text}".encode()).hexdigest()
    return str(uuid.UUID(digest[:32]))


def _search(config, agent_id, vector, limit, min_score=None):
    payload = {
        "vector": vector,
        "limit": limit,
        "with_payload": True,
        "filter": {"must": [
            {"key": "agent", "match": {"value": agent_id}}]},
    }
    if min_score is not None:
        payload["score_threshold"] = min_score
    result = _qdrant(
        config, "POST",
        f"/collections/{COLLECTION}/points/search", payload)
    return result.get("result") or []


def store_fact(config, agent_id, text, source="auto",
               source_session=""):
    """Insert one fact, deduplicating and updating near matches.

    Above DEDUP_SCORE the same fact already exists: refresh its
    date/source and keep one copy. Between UPDATE and DEDUP it
    is the same topic with new content (moved house, changed
    preference): replace that point's text and vector. Returns
    "stored" / "duplicate" / "updated" / None (unavailable).
    """
    text = " ".join(str(text).split())[:MAX_FACT_CHARS]
    if not text or not available(config):
        return None
    vector = embed(config, text, "passage")
    if vector is None:
        return None
    try:
        near = _search(config, agent_id, vector, 1)
        now = datetime.now(timezone.utc).isoformat()
        if near and near[0].get("score", 0) >= DEDUP_SCORE:
            point = near[0]
            payload = dict(point.get("payload") or {})
            payload["date"] = now
            _qdrant(config, "POST",
                    f"/collections/{COLLECTION}/points/payload",
                    {"payload": payload, "points": [point["id"]]})
            return "duplicate"
        if near and near[0].get("score", 0) >= UPDATE_SCORE and \
                source == "auto":
            point_id = near[0]["id"]
            outcome = "updated"
        else:
            point_id = _point_id(agent_id, text, source_session)
            outcome = "stored"
        _qdrant(config, "PUT",
                f"/collections/{COLLECTION}/points?wait=true",
                {"points": [{
                    "id": point_id,
                    "vector": vector,
                    "payload": {
                        "agent": agent_id,
                        "text": text,
                        "source": source,
                        "source_session": source_session or "",
                        "date": now,
                    }}]})
        return outcome
    except Exception as error:
        errors.log_private("store_fact failed", error)
        return None


def retrieve(config, definition, query_text, session_id="",
             no_memory=False):
    """Relevant facts for this turn, best first. [] when off/down."""
    if no_memory or session_id_no_memory(session_id):
        return []
    if not _settings(config)["enabled"] or not query_text.strip():
        return []
    if not available(config):
        return []
    vector = embed(config, query_text[:2000], "query")
    if vector is None:
        return []
    settings = _settings(config)
    try:
        hits = _search(
            config, definition["id"], vector,
            int(settings["retrieve_limit"]) + 3,
            min_score=float(settings["min_score"]))
    except Exception as error:
        errors.log_private("memory retrieve failed", error)
        return []
    facts = []
    seen = set()
    for hit in hits:
        payload = hit.get("payload") or {}
        text = payload.get("text") or ""
        if not text or text in seen:
            continue
        if session_id and \
                payload.get("source_session") == session_id:
            continue  # already in this conversation's history
        seen.add(text)
        facts.append(text)
        if len(facts) >= int(settings["retrieve_limit"]):
            break
    return facts


def prompt_layer(facts):
    """System-layer text for retrieved facts, or empty string."""
    if not facts:
        return ""
    lines = "\n".join(f"- {fact}" for fact in facts)
    return ("זיכרון ארוך־טווח רלוונטי (נשלף אוטומטית, יכול "
            "להיות מיושן; אם המשתמש מתקן, האמן לו):\n" + lines)


# -- listing / editing from the interface -----------------------

def list_memories(config, definition):
    result = {
        "agent": definition["id"],
        "auto": agent_auto(definition),
        "global_auto": global_auto(config),
        "enabled": available(config),
        "memories": [],
    }
    if not result["enabled"]:
        return result
    try:
        points = []
        offset = None
        while True:
            payload = {
                "limit": 256,
                "with_payload": True,
                "filter": {"must": [{
                    "key": "agent",
                    "match": {"value": definition["id"]}}]},
            }
            if offset is not None:
                payload["offset"] = offset
            page = (_qdrant(
                config, "POST",
                f"/collections/{COLLECTION}/points/scroll",
                payload).get("result") or {})
            points.extend(page.get("points") or [])
            offset = page.get("next_page_offset")
            if offset is None:
                break
        memories = []
        for point in points:
            payload = point.get("payload") or {}
            memories.append({
                "id": point["id"],
                "text": payload.get("text", ""),
                "source": payload.get("source", "auto"),
                "source_session": payload.get("source_session", ""),
                "date": payload.get("date", ""),
            })
        memories.sort(key=lambda m: m["date"], reverse=True)
        result["memories"] = memories
    except Exception as error:
        errors.log_private("list memories failed", error)
        result["enabled"] = False
    return result


def _owned_point(config, agent_id, point_id):
    """The point if it belongs to this agent, else None."""
    result = _qdrant(
        config, "POST", f"/collections/{COLLECTION}/points",
        {"ids": [point_id], "with_payload": True})
    points = result.get("result") or []
    if not points:
        return None
    if (points[0].get("payload") or {}).get("agent") != agent_id:
        return None
    return points[0]


def delete_memory(config, definition, point_id):
    if not available(config):
        return {"error": "memory unavailable", "http_status": 503}
    try:
        if _owned_point(config, definition["id"], point_id) is None:
            return {"error": "memory not found", "http_status": 404}
        _qdrant(config, "POST",
                f"/collections/{COLLECTION}/points/delete?wait=true",
                {"points": [point_id]})
        return {"deleted": True, "id": point_id}
    except Exception as error:
        errors.log_private("delete memory failed", error)
        return {"error": "memory unavailable", "http_status": 503}


def update_memory(config, definition, point_id, text):
    text = " ".join(str(text or "").split())[:MAX_FACT_CHARS]
    if not text:
        return {"error": "text must not be empty", "http_status": 400}
    if not available(config):
        return {"error": "memory unavailable", "http_status": 503}
    vector = embed(config, text, "passage")
    if vector is None:
        return {"error": "memory unavailable", "http_status": 503}
    try:
        point = _owned_point(config, definition["id"], point_id)
        if point is None:
            return {"error": "memory not found", "http_status": 404}
        payload = dict(point.get("payload") or {})
        payload["text"] = text
        payload["date"] = datetime.now(timezone.utc).isoformat()
        _qdrant(config, "PUT",
                f"/collections/{COLLECTION}/points?wait=true",
                {"points": [{"id": point_id, "vector": vector,
                             "payload": payload}]})
        return {"updated": True, "id": point_id, "text": text}
    except Exception as error:
        errors.log_private("update memory failed", error)
        return {"error": "memory unavailable", "http_status": 503}


def add_memory(config, definition, text):
    outcome = store_fact(config, definition["id"], text,
                         source="manual")
    if outcome is None:
        return {"error": "memory unavailable", "http_status": 503}
    return {"added": True, "outcome": outcome}


def delete_session_memories(config, agent_id, session_id):
    """Conversation deleted -> its auto memories go with it."""
    if not available(config):
        return
    try:
        _qdrant(config, "POST",
                f"/collections/{COLLECTION}/points/delete?wait=true",
                {"filter": {"must": [
                    {"key": "agent",
                     "match": {"value": agent_id}},
                    {"key": "source_session",
                     "match": {"value": session_id}},
                    {"key": "source",
                     "match": {"value": "auto"}},
                ]}})
    except Exception as error:
        errors.log_private("delete session memories failed", error)


def delete_agent_memories(config, agent_id):
    if not available(config):
        return
    try:
        _qdrant(config, "POST",
                f"/collections/{COLLECTION}/points/delete?wait=true",
                {"filter": {"must": [
                    {"key": "agent",
                     "match": {"value": agent_id}}]}})
    except Exception as error:
        errors.log_private("delete agent memories failed", error)


# -- import approved memory.md once -----------------------------

_imported = set()
_import_lock = threading.Lock()


def import_memory_md(config, definition, home):
    """Chunk memory.md into the collection, once per agent.

    Idempotent: point ids derive from agent+text, and store_fact
    deduplicates, so a restart re-import stores nothing new.
    """
    agent_id = definition["id"]
    with _import_lock:
        if agent_id in _imported:
            return
        _imported.add(agent_id)
    try:
        with open(os.path.join(home, "memory.md"),
                  encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return
    chunks = []
    for block in re.split(r"\n\s*\n", text):
        block = block.strip()
        if not block or block.startswith("#"):
            # Heading lines carry date/source, not a fact; keep
            # any non-heading lines under them as their own chunk.
            lines = [ln for ln in block.splitlines()
                     if ln.strip() and not ln.startswith("#")]
            block = "\n".join(lines).strip()
            if not block:
                continue
        for line in block.splitlines():
            line = line.strip().lstrip("-*• ").strip()
            if len(line) >= 8:
                chunks.append(line)
    for chunk in chunks[:200]:
        store_fact(config, agent_id, chunk, source="memory.md")


# -- automatic extraction after a turn --------------------------

_pending = {}
_pending_lock = threading.Lock()
_worker_started = False


def schedule_extraction(config, definition, session_id,
                        user_text, reply_text, ask_brain,
                        no_memory=False):
    """Queue fact extraction for this turn, debounced per session.

    Called after the reply is saved; never blocks the chat.
    Rapid turns in one session coalesce: turns in one session
    accumulate and extract as one batch after a quiet debounce, so the
    brain is not billed an extra call for every message in a
    burst. A short or empty user message extracts nothing.
    """
    if no_memory or session_id_no_memory(session_id):
        return
    if not _settings(config)["enabled"]:
        return
    if not global_auto(config) or not agent_auto(definition):
        return
    if len((user_text or "").strip()) < EXTRACT_MIN_USER_CHARS:
        return
    if not reply_text or reply_text.startswith("["):
        return
    key = (definition["id"], session_id)
    with _pending_lock:
        job = _pending.get(key) or {
            "config": config, "definition": definition,
            "session": session_id, "turns": [],
            "ask_brain": ask_brain,
        }
        # Accumulate, never drop: a burst extracts as one batch.
        job["turns"] = (job["turns"] + [(user_text, reply_text)])[-6:]
        job["due"] = time.monotonic() + EXTRACT_DEBOUNCE_SECONDS
        _pending[key] = job
        global _worker_started
        if not _worker_started:
            _worker_started = True
            threading.Thread(target=_extract_worker,
                             daemon=True).start()


def _extract_worker():
    while True:
        time.sleep(2)
        now = time.monotonic()
        ready = []
        with _pending_lock:
            for key, job in list(_pending.items()):
                if job["due"] <= now:
                    ready.append(job)
                    del _pending[key]
        for job in ready:
            try:
                _extract_now(job)
            except Exception as error:
                errors.log_private("memory extraction failed", error)


def _extract_now(job):
    config = job["config"]
    definition = job["definition"]
    if session_id_no_memory(job["session"]):
        return
    if not global_auto(config) or not agent_auto(definition):
        return
    turn = "\n\n".join(
        f"User: {user[:3000]}\nAssistant: {reply[:2000]}"
        for user, reply in job["turns"])
    messages = [
        {"role": "system", "content": EXTRACT_INSTRUCTION},
        {"role": "user", "content": turn},
    ]
    extract_def = dict(definition)
    extract_def["temperature"] = 0
    result = job["ask_brain"](config, extract_def, messages, [],
                              timeout=300)
    if not isinstance(result, dict) or result.get("error"):
        return
    message = result.get("message") or {}
    content = result.get("content") or (
        message.get("content") if isinstance(message, dict)
        else "")
    facts = _parse_facts(content)
    for fact in facts[:MAX_FACTS_PER_TURN]:
        outcome = store_fact(
            config, definition["id"], fact, source="auto",
            source_session=job["session"])
        if outcome:
            errors.log_info(
                f"memory {outcome} for {definition['id']}: {fact[:80]}")


def _parse_facts(content):
    """JSON array of strings out of the brain's reply, or []."""
    if not isinstance(content, str):
        return []
    match = re.search(r"\[.*\]", content, re.DOTALL)
    if not match:
        return []
    try:
        data = json.loads(match.group(0))
    except ValueError:
        return []
    if not isinstance(data, list):
        return []
    return [str(item).strip() for item in data
            if isinstance(item, str) and len(item.strip()) >= 4]
