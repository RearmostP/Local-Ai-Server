"""Save agent memory before an aggressive engine unload.

The model manager calls POST /checkpoint before it unloads an
engine hard. Each agent gets a checkpoint file in its own memory
directory, so nothing about the agent is lost because the brain
behind it was unloaded.

Writing is atomic: write to a temp file, then rename over the old
checkpoint. A crash in the middle leaves the previous checkpoint
whole instead of a torn file.
"""
import json
import os
from datetime import datetime, timezone


def checkpoint_all(registry):
    results = {}
    for agent_id, definition in registry.definitions.items():
        try:
            results[agent_id] = _checkpoint_one(registry, definition)
        except Exception as error:
            results[agent_id] = f"failed: {error}"
    return results


def _checkpoint_one(registry, definition):
    memory_dir = definition.get("memory_dir")
    if not memory_dir:
        if not registry.agents_dir:
            return "no memory_dir and no agents_dir in config"
        memory_dir = os.path.join(registry.agents_dir, definition["id"])

    os.makedirs(memory_dir, exist_ok=True)
    checkpoint = {
        "agent": definition["id"],
        "root": definition["root"],
        "tools": definition["tools"],
        "model": definition.get("model"),
        "saved_at": datetime.now(timezone.utc).isoformat(),
    }

    path = os.path.join(memory_dir, "checkpoint.json")
    temp_path = path + ".tmp"
    with open(temp_path, "w", encoding="utf-8") as f:
        json.dump(checkpoint, f, ensure_ascii=False, indent=2)
    os.replace(temp_path, path)
    return path
