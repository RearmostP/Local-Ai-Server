"""Snapshot agent memory before an aggressive engine unload.

The model manager calls POST /checkpoint before it unloads an
engine hard. Each agent gets checkpoint.json in its own memory
directory: a snapshot of the agent's definition plus the actual
contents of SOUL.md, USER.md and memory/MEMORY.md at that moment
(each capped, truncation marked). Sessions and attachments are
not copied. The originals already live on disk and an engine
unload does not delete them; the checkpoint is a point-in-time
copy to recover from, not the only place memory exists.

Writing is atomic: write to a unique temp file, then rename over
the old checkpoint. A crash in the middle leaves the previous
checkpoint whole instead of a torn file. The result per agent is
"saved" or "failed" — no file paths or exception text leave the
service; failures are logged privately.
"""
import json
import os
import uuid
from datetime import datetime, timezone

import errors

SNAPSHOT_FILES = ["SOUL.md", "USER.md", os.path.join("memory", "MEMORY.md")]
MAX_SNAPSHOT_CHARS = 1_000_000


def checkpoint_all(registry):
    results = {}
    for agent_id, definition in registry.definitions.items():
        try:
            results[agent_id] = _checkpoint_one(registry, definition)
        except Exception as error:
            errors.log_private(f"checkpoint {agent_id} failed", error)
            results[agent_id] = "failed"
    return results


def _snapshot_file(memory_dir, relative_path):
    """File contents, None when missing, truncation marked."""
    path = os.path.join(memory_dir, relative_path)
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read(MAX_SNAPSHOT_CHARS + 1)
    except OSError:
        return None
    if len(text) > MAX_SNAPSHOT_CHARS:
        return {"text": text[:MAX_SNAPSHOT_CHARS], "truncated": True}
    return {"text": text, "truncated": False}


def _checkpoint_one(registry, definition):
    memory_dir = definition.get("memory_dir")
    if not memory_dir:
        if not registry.agents_dir:
            errors.log_private(
                "checkpoint skipped",
                f"agent {definition.get('id')}: no memory_dir/agents_dir")
            return "failed"
        memory_dir = os.path.join(registry.agents_dir, definition["id"])

    os.makedirs(memory_dir, exist_ok=True)
    checkpoint = {
        "agent": definition["id"],
        "root": bool(definition.get("root")),
        "root_capable": bool(definition.get("root_capable")),
        "tools": definition.get("tools", []),
        "model": definition.get("model"),
        "saved_at": datetime.now(timezone.utc).isoformat(),
        "files": {
            relative: _snapshot_file(memory_dir, relative)
            for relative in SNAPSHOT_FILES
        },
    }

    path = os.path.join(memory_dir, "checkpoint.json")
    temp_path = f"{path}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        with open(temp_path, "w", encoding="utf-8") as f:
            json.dump(checkpoint, f, ensure_ascii=False, indent=2)
        os.replace(temp_path, path)
    except OSError:
        try:
            os.remove(temp_path)
        except OSError:
            pass
        raise
    return "saved"
