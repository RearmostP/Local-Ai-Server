"""File tools: read, write, edit, list.

Nanobot pattern: read with line pagination, write creates parent
directories, edit is an exact search-and-replace, list shows one
directory. Every path goes through permissions.resolve_path first.
"""
import os

from permissions import resolve_path


def read_file(config, root, path, offset=0, limit=400):
    full = resolve_path(config, path, root)
    with open(full, encoding="utf-8", errors="replace") as f:
        lines = f.read().splitlines()
    offset = max(0, int(offset or 0))
    limit = max(1, int(limit or 400))
    chunk = lines[offset:offset + limit]
    head = f"[{full}: lines {offset}-{offset + len(chunk)} of {len(lines)}]\n"
    return head + "\n".join(chunk)


def write_file(config, root, path, content):
    full = resolve_path(config, path, root)
    os.makedirs(os.path.dirname(full) or ".", exist_ok=True)
    with open(full, "w", encoding="utf-8") as f:
        f.write(content)
    return f"wrote {len(content)} chars to {full}"


def edit_file(config, root, path, old_text, new_text):
    full = resolve_path(config, path, root)
    with open(full, encoding="utf-8") as f:
        text = f.read()
    count = text.count(old_text)
    if count == 0:
        raise ValueError("old_text not found; read the file and copy it exactly")
    if count > 1:
        raise ValueError(f"old_text appears {count} times; give more context")
    with open(full, "w", encoding="utf-8") as f:
        f.write(text.replace(old_text, new_text, 1))
    return f"edited {full}: replaced {len(old_text)} chars with {len(new_text)}"


def list_dir(config, root, path="."):
    full = resolve_path(config, path or ".", root)
    entries = []
    for name in sorted(os.listdir(full)):
        entry = os.path.join(full, name)
        kind = "dir" if os.path.isdir(entry) else "file"
        size = os.path.getsize(entry) if kind == "file" else 0
        entries.append(f"{kind}\t{size}\t{name}")
    return f"[{full}]\n" + ("\n".join(entries) if entries else "(empty)")
