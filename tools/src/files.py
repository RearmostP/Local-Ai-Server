"""File tools: read, write, edit, list.

Nanobot pattern: read with streamed line pagination (the file is
never loaded whole), write creates parent
directories, edit is an exact search-and-replace, list shows one
directory. Every path goes through permissions.resolve_path first.
"""
import contextlib
import os
import threading

from permissions import (
    Rejected, ToolError, allowed_dirs, open_checked, resolve_path)


MAX_LINE_BYTES = 65536
MAX_READ_LINES = 2000
MAX_EDIT_BYTES = 5 * 1024 * 1024

# One lock per edited path, kept for the life of the process. The
# set of paths an agent edits is small, and keeping the lock avoids
# a create/delete race between two editors of the same file.
_EDIT_LOCKS = {}
_EDIT_LOCKS_GUARD = threading.Lock()


@contextlib.contextmanager
def _edit_lock(full):
    with _EDIT_LOCKS_GUARD:
        lock = _EDIT_LOCKS.setdefault(full, threading.Lock())
    with lock:
        yield


def _read_line_capped(f):
    """One line as text, or None at EOF.

    A single line longer than MAX_LINE_BYTES is truncated and the
    rest of it discarded in chunks, so a file with no newlines
    cannot load whole into memory either.
    """
    data = f.readline(MAX_LINE_BYTES + 1)
    if not data:
        return None
    truncated = False
    if len(data) > MAX_LINE_BYTES and not data.endswith(b"\n"):
        truncated = True
        while True:
            rest = f.readline(MAX_LINE_BYTES)
            if not rest or rest.endswith(b"\n"):
                break
        data = data[:MAX_LINE_BYTES]
    text = data.decode("utf-8", "replace").rstrip("\r\n")
    if truncated:
        text += f" ... (line truncated at {MAX_LINE_BYTES} bytes)"
    return text


def read_file(config, root, path, offset=0, limit=400):
    """Streamed read: skip offset lines, take limit, peek one more.

    The whole file is never loaded, and the header does not claim a
    total line count it did not count; it says whether more follows.
    """
    offset = max(0, int(offset or 0))
    limit = min(MAX_READ_LINES, max(1, int(limit or 400)))
    chunk = []
    handle, full = open_checked(config, path, root, "rb")
    with handle as f:
        for _ in range(offset):
            if _read_line_capped(f) is None:
                break
        while len(chunk) < limit:
            line = _read_line_capped(f)
            if line is None:
                break
            chunk.append(line)
        more = _read_line_capped(f) is not None if chunk else False
    end = offset + len(chunk)
    tail = "more lines follow" if more else "end of file"
    head = f"[{full}: lines {offset}-{end}, {tail}]\n"
    return head + "\n".join(chunk)


def write_file(config, root, path, content):
    full = resolve_path(config, path, root)
    parent = os.path.dirname(full) or "."
    os.makedirs(parent, exist_ok=True)
    if not root:
        # Re-check after makedirs: a swapped symlink parent must
        # not redirect the write outside the allowed dirs.
        real_parent = os.path.realpath(parent)
        if not any(real_parent == a or
                   real_parent.startswith(a + os.sep)
                   for a in allowed_dirs(config)):
            raise Rejected("path is outside the allowed directories")
    handle, full = open_checked(config, path, root, "w")
    with handle as f:
        f.write(content)
    return f"wrote {len(content)} chars to {full}"


def _version(stat):
    """Identity of one file version, for the edit race check."""
    return (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size)


def edit_file(config, root, path, old_text, new_text):
    """Exact search-and-replace on one open file description.

    The file is opened once, read and rewritten through the same
    fd, under a per-path lock, so two editors through this service
    serialize instead of the second silently overwriting the first
    from a stale copy. Before writing, the path is stat'ed again:
    if something outside the lock changed or replaced the file
    since the read, the edit aborts instead of clobbering it.
    """
    if not old_text:
        raise ToolError("old_text must not be empty")
    full = resolve_path(config, path, root)
    # Edit loads the file whole, so cap it: a huge log must not
    # spike RAM. read_file stays the way to view big files; edit
    # is for source-sized files.
    try:
        cap = int(config.get("edit_max_bytes", MAX_EDIT_BYTES))
    except (TypeError, ValueError):
        cap = MAX_EDIT_BYTES
    cap = max(1024, cap)
    with _edit_lock(full):
        handle, full = open_checked(config, path, root, "r+")
        with handle as f:
            before = os.fstat(f.fileno())
            if before.st_size > cap:
                raise ToolError(
                    f"file too large to edit ({before.st_size} bytes, "
                    f"cap {cap}); use read_file to view it in parts")
            text = f.read(cap + 1)
            if len(text.encode("utf-8")) > cap:
                raise ToolError(
                    f"file too large to edit (cap {cap} bytes)")
            count = text.count(old_text)
            if count == 0:
                raise ToolError(
                    "old_text not found; read the file and copy it "
                    "exactly")
            if count > 1:
                raise ToolError(
                    f"old_text appears {count} times; give more "
                    "context")
            try:
                now = os.stat(full)
            except OSError:
                raise ToolError(
                    "file changed during edit; read it again and "
                    "retry")
            if _version(now) != _version(before):
                raise ToolError(
                    "file changed during edit; read it again and "
                    "retry")
            f.seek(0)
            f.truncate()
            f.write(text.replace(old_text, new_text, 1))
            f.flush()
            os.fsync(f.fileno())
    return f"edited {full}: replaced {len(old_text)} chars with {len(new_text)}"


def list_dir(config, root, path="."):
    """List one directory; one bad entry never fails the listing.

    A broken symlink or an entry deleted between listing and stat
    is shown as unreadable, with the rest of the directory intact.
    """
    full = resolve_path(config, path or ".", root)
    with os.scandir(full) as scan:
        found = sorted(scan, key=lambda entry: entry.name)
    entries = []
    for entry in found:
        try:
            if entry.is_dir():
                entries.append(f"dir\t0\t{entry.name}")
            else:
                size = entry.stat().st_size
                entries.append(f"file\t{size}\t{entry.name}")
        except OSError:
            entries.append(f"unreadable\t-\t{entry.name}")
    return f"[{full}]\n" + ("\n".join(entries) if entries else "(empty)")
