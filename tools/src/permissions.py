"""Permissions, enforced in the tools service, not the agent.

Every call carries the agent name and the root flag from the chat.
The flag alone grants nothing: server.py honors root only when the
X-Root-Token header matches the root token file. Root is a per-chat
switch in the interface, not access to the operating system root
user.

Three tool levels, from config.json:
  always       read, list, web: no path restriction beyond allowed
               dirs for file reads without root
  allowed_dir  write, edit, exec inside an allowed dir
  root         exec outside an allowed dir

Levels are a whitelist and fail closed: a missing level or a typo
such as "roo" refuses the call instead of silently opening the
tool. config.py also validates the levels at load, and server.py
refuses to start when a level names an unknown tool or a known
tool has no level.

Without root, every file path must resolve inside an allowed dir
after resolving ".." and symlinks, so a path cannot escape. With
root, allowed_dirs does not apply.

Error messages here are client-safe: they never carry server paths
or the allowed-dirs list. The detailed error goes to the server
log only (see server.py).
"""
import os

VALID_LEVELS = ("always", "allowed_dir", "root")


class Rejected(Exception):
    """A call the permissions refused. Logged, returned to the brain.

    The message is shown to the caller, so it must stay generic:
    no filesystem paths, no allowed-dirs list.
    """


class ToolError(Exception):
    """A tool failure with a client-safe explanation.

    Tools raise this for failures the brain can act on (old_text
    not found, non-public URL, file changed during edit). Any
    other exception is reported to the caller as a generic error
    by server.py, with the detail kept in the server log.
    """


def allowed_dirs(config):
    return [os.path.realpath(d) for d in config.get("allowed_dirs", [])]


def resolve_path(config, path, root):
    """Absolute real path, checked against allowed dirs unless root."""
    if not path or not isinstance(path, str):
        raise Rejected("empty path")
    dirs = allowed_dirs(config)
    if os.path.isabs(path):
        full = os.path.realpath(path)
    else:
        base = dirs[0] if dirs else os.getcwd()
        full = os.path.realpath(os.path.join(base, path))
    if root:
        return full
    for allowed in dirs:
        if full == allowed or full.startswith(allowed + os.sep):
            return full
    raise Rejected("path is outside the allowed directories")


def check_level(config, tool_name, root, path=None):
    """Refuse a call whose level the root flag does not cover.

    Fail closed: only the three known levels pass. A missing or
    misspelled level refuses the call, so a config typo can never
    quietly drop a root requirement.
    """
    level = config.get("tool_levels", {}).get(tool_name)
    if level not in VALID_LEVELS:
        raise Rejected(
            "tool is not configured with a valid permission level")
    if level == "root" and not root:
        raise Rejected(f"tool {tool_name} requires root")
    # allowed_dir tools are path-checked by resolve_path; exec gets
    # its working dir checked the same way in shell.py.
    return level


def open_checked(config, path, root, mode="rb"):
    """Open a path without following a swapped final symlink.

    resolve_path checks the real path, but a symlink swapped in
    after the check could redirect the open. Without root, open
    with O_NOFOLLOW on the final component and verify the opened
    fd still resolves inside an allowed dir. With root the fence
    is lifted by design, so this is a plain open.

    Text modes are UTF-8 explicitly, so behaviour does not depend
    on the locale the service was started under.
    """
    full = resolve_path(config, path, root)
    encoding = None if "b" in mode else "utf-8"
    if root:
        return open(full, mode, encoding=encoding), full
    if "+" in mode:
        flags = os.O_RDWR
    elif "r" in mode:
        flags = os.O_RDONLY
    else:
        flags = os.O_WRONLY
    if "w" in mode:
        flags |= os.O_CREAT | os.O_TRUNC
    if "a" in mode:
        flags |= os.O_CREAT | os.O_APPEND
    flags |= getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(full, flags, 0o644)
    try:
        real = os.path.realpath(f"/proc/self/fd/{fd}")
        # Deleted-but-open files get a " (deleted)" suffix.
        real = real.removesuffix(" (deleted)")
        if not any(real == a or real.startswith(a + os.sep)
                   for a in allowed_dirs(config)):
            raise Rejected("path escaped the allowed directories")
    except BaseException:
        os.close(fd)
        raise
    return os.fdopen(fd, mode, encoding=encoding), full
