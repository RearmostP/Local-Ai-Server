"""File tools: read, write, edit, list.

Nanobot pattern: read with streamed line pagination (the file is
never loaded whole), write creates parent directories without
following a symlink out of the allowed dirs, edit is an exact
search-and-replace that preserves the file's bytes (line endings
included) outside the replaced text, list shows one directory.
Every path goes through permissions.resolve_path first.
"""
import contextlib
import errno
import os
import stat
import threading

from permissions import (
    Rejected, ToolError, allowed_dirs, inside_dirs, is_sensitive_path,
    open_checked, resolve_path)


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


def _ensure_parent_dir(config, root, full):
    """Create full's parent directories, never outside the fence.

    Plain makedirs follows symlinks: a parent component swapped
    for a symlink to outside (after resolve_path, before the
    create) would create directories out there even though the
    write itself is then refused -- a side effect that survives
    the refusal. Without root, walk down from the allowed dir
    one component at a time through directory fds, opening each
    component with O_NOFOLLOW: a symlink component fails the
    open before anything is created beyond it. `full` is already
    resolved, so a symlink that legitimately points inside the
    allowed dirs still works -- its target is what gets walked.
    """
    parent = os.path.dirname(full) or "."
    if root:
        os.makedirs(parent, exist_ok=True)
        return
    base = next((a for a in allowed_dirs(config)
                 if parent == a or parent.startswith(a + os.sep)),
                None)
    if base is None:
        raise Rejected("path is outside the allowed directories")
    if not os.path.isdir(base):
        # The allowed dir itself is operator-configured; creating
        # it (at its resolved location) is not the agent escaping.
        os.makedirs(base, exist_ok=True)
    relative = os.path.relpath(parent, base)
    if relative == ".":
        return
    parts = relative.split(os.sep)
    if any(part in ("", ".", "..") for part in parts):
        raise Rejected("path is outside the allowed directories")
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY | nofollow)
    except OSError:
        raise Rejected("path is outside the allowed directories")
    try:
        for part in parts:
            try:
                os.mkdir(part, 0o777, dir_fd=fd)
            except FileExistsError:
                pass
            try:
                next_fd = os.open(
                    part, os.O_RDONLY | os.O_DIRECTORY | nofollow,
                    dir_fd=fd)
            except OSError as error:
                # O_NOFOLLOW|O_DIRECTORY on a symlink reports
                # ELOOP or ENOTDIR depending on the target, so
                # ask lstat directly: a symlink component could
                # lead outside the fence and is refused as such.
                try:
                    is_link = stat.S_ISLNK(
                        os.lstat(part, dir_fd=fd).st_mode)
                except OSError:
                    is_link = False
                if is_link or error.errno == errno.ELOOP:
                    raise Rejected(
                        "path is outside the allowed directories")
                raise ToolError("parent path is not a directory")
            os.close(fd)
            fd = next_fd
    finally:
        os.close(fd)


def write_file(config, root, path, content):
    full = resolve_path(config, path, root)
    _ensure_parent_dir(config, root, full)
    handle, full = open_checked(config, path, root, "w",
                                 resolved=full)
    with handle as f:
        f.write(content)
    return f"wrote {len(content)} chars to {full}"


def _version(file_stat):
    """Identity of one file version, for the edit race check."""
    return (file_stat.st_dev, file_stat.st_ino,
            file_stat.st_mtime_ns, file_stat.st_size)


def edit_file(config, root, path, old_text, new_text):
    """Exact search-and-replace on one open file description.

    The file is opened once, read and rewritten through the same
    fd, under a per-path lock, so two editors through this service
    serialize instead of the second silently overwriting the first
    from a stale copy. Before writing, the path is stat'ed again:
    if something outside the lock changed or replaced the file
    since the read, the edit aborts instead of clobbering it.

    The read and write are binary, capped in bytes while reading:
    text mode with universal newlines would silently rewrite a
    CRLF file as LF everywhere, and reading cap+1 characters of
    multibyte UTF-8 could hold ~4x the byte cap in RAM before
    the check. Bytes outside the replaced text are preserved
    exactly. If old_text uses "\\n" but the file stores CRLF (or
    CR) endings -- read_file strips them, so that is what a
    caller copies -- the search is retried with the file's
    endings, and new_text gets the same endings.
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
        handle, full = open_checked(config, path, root, "r+b",
                                     resolved=full)
        with handle as f:
            before = os.fstat(f.fileno())
            if before.st_size > cap:
                raise ToolError(
                    f"file too large to edit ({before.st_size} bytes, "
                    f"cap {cap}); use read_file to view it in parts")
            # cap+1 bytes: the cap is enforced while reading, in
            # the unit it is declared in, whatever the encoding.
            data = f.read(cap + 1)
            if len(data) > cap:
                raise ToolError(
                    f"file too large to edit (cap {cap} bytes)")
            old_bytes = old_text.encode("utf-8")
            new_bytes = new_text.encode("utf-8")
            candidates = [(old_bytes, new_bytes)]
            ending = (b"\r\n" if b"\r\n" in data else
                      b"\r" if b"\r" in data and b"\n" not in data
                      else None)
            if ending and b"\n" in old_bytes:
                def with_ending(raw):
                    return raw.replace(
                        b"\r\n", b"\n").replace(
                        b"\r", b"\n").replace(b"\n", ending)
                variant = (with_ending(old_bytes),
                           with_ending(new_bytes))
                if variant[0] != old_bytes:
                    candidates.append(variant)
            chosen = None
            count = 0
            for candidate_old, candidate_new in candidates:
                count = data.count(candidate_old)
                if count:
                    chosen = (candidate_old, candidate_new)
                    break
            if chosen is None:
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
            f.write(data.replace(chosen[0], chosen[1], 1))
            f.flush()
            os.fsync(f.fileno())
    return f"edited {full}: replaced {len(old_text)} chars with {len(new_text)}"


def list_dir(config, root, path="."):
    """List one directory; one bad entry never fails the listing.

    A broken symlink or an entry deleted between listing and stat
    is shown as unreadable, with the rest of the directory intact.
    In a readonly agent's broad system read scope, sensitive
    entries (secrets, logs, conversations, ...) are not even
    named: the listing filters them out, matching read_file's
    refusal. Inside the agent's own sandbox nothing is filtered.
    """
    full = resolve_path(config, path or ".", root, access="read")
    broad = not inside_dirs(full, allowed_dirs(config)) and not (
        root and config.get("tool_profile") != "readonly")
    with os.scandir(full) as scan:
        found = sorted(scan, key=lambda entry: entry.name)
    entries = []
    for entry in found:
        if broad and is_sensitive_path(
                config, os.path.realpath(
                    os.path.join(full, entry.name))):
            continue
        try:
            if entry.is_dir():
                entries.append(f"dir\t0\t{entry.name}")
            else:
                size = entry.stat().st_size
                entries.append(f"file\t{size}\t{entry.name}")
        except OSError:
            entries.append(f"unreadable\t-\t{entry.name}")
    return f"[{full}]\n" + ("\n".join(entries) if entries else "(empty)")
