"""Prompt hierarchy: what the agent sends to the brain, every time.

The model is only a brain. The agent owns memory and personality,
and builds the prompt from layers, each with importance and weight:

  1. personality   SOUL.md        weight 100, always, first
  2. user profile  USER.md        weight 80
  3. long memory   memory/MEMORY.md  weight 60
  4. session       current chat   weight 40, last

Higher weight layers come first and are never dropped. When the
prompt must shrink, lower layers shrink first. This pattern follows
how nanobot and similar personal agents structure an agent workspace:
personality and memory as Markdown files, sessions separate.
"""
import os

LAYERS = [
    ("personality", "SOUL.md", 100),
    ("user", "USER.md", 80),
    ("memory", os.path.join("memory", "MEMORY.md"), 60),
]


def read_layer(workspace, relative_path):
    path = os.path.join(workspace, relative_path)
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def build_prompt(workspace, session_messages):
    """Assemble system prompt from layers, then the session."""
    parts = []
    for name, relative_path, weight in LAYERS:
        text = read_layer(workspace, relative_path)
        if text:
            parts.append({"layer": name, "weight": weight, "text": text})

    system = "\n\n".join(part["text"] for part in parts)
    messages = [{"role": "system", "content": system}] if system else []
    messages.extend(session_messages)
    return {"messages": messages, "layers": [p["layer"] for p in parts]}
