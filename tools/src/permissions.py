"""Permissions, enforced in the tools service, not the agent.

Every call carries the agent name and the root flag from the chat.
The flag alone grants nothing: server.py honors root only when the
X-Root-Token header matches the root token file. Root is a per-chat
switch in the interface, not access to the operating system root
user.

Four tool levels, from config/system.json:
  always       read, list, web: no path restriction beyond allowed
               dirs for file reads without root
  allowed_dir  write, edit, exec inside an allowed dir
  root         only with the root flag (and its token)
  disabled     never runs, root included; this is how a tool is
               switched off ("root" alone does not disable it)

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

VALID_LEVELS = ("always", "allowed_dir", "root", "disabled")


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


# realpath() of every allowed dir on every call is several
# syscalls per tool call for a list that only changes with the
# config. Cache by the configured tuple: a config edit is a new
# key. (Retargeting a symlink that an allowed dir points through
# needs a restart to be picked up; candidate paths are still
# realpath'ed fresh in resolve_path, so a retargeted dir fails
# closed -- its new target does not match the cached old one.)
_ALLOWED_DIRS_CACHE = {}


def allowed_dirs(config):
    configured = tuple(config.get("allowed_dirs", []))
    cached = _ALLOWED_DIRS_CACHE.get(configured)
    if cached is None:
        if len(_ALLOWED_DIRS_CACHE) >= 16:
            _ALLOWED_DIRS_CACHE.clear()
        cached = tuple(os.path.realpath(d) for d in configured)
        _ALLOWED_DIRS_CACHE[configured] = cached
    # A copy, so a caller mutating the list cannot poison the cache.
    return list(cached)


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

    Fail closed: only the known levels pass. A missing or
    misspelled level refuses the call, so a config typo can never
    quietly drop a root requirement. "disabled" refuses every
    call, root included.
    """
    level = config.get("tool_levels", {}).get(tool_name)
    if level not in VALID_LEVELS:
        raise Rejected(
            "tool is not configured with a valid permission level")
    if level == "disabled":
        raise Rejected(f"tool {tool_name} is disabled")
    if level == "root" and not root:
        raise Rejected(f"tool {tool_name} requires root")
    # allowed_dir tools are path-checked by resolve_path; exec gets
    # its working dir checked the same way in shell.py.
    return level


def open_checked(config, path, root, mode="rb", resolved=None):
    """Open a path without following a swapped final symlink.

    resolve_path checks the real path, but a symlink swapped in
    after the check could redirect the open. Without root, open
    with O_NOFOLLOW on the final component and verify the opened
    fd still resolves inside an allowed dir. With root the fence
    is lifted by design, so this is a plain open.

    A caller that just resolved this same path passes it as
    `resolved` to skip resolving twice; the O_NOFOLLOW + fd check
    below still guards against a swap since that resolve.

    Text modes are UTF-8 explicitly, so behaviour does not depend
    on the locale the service was started under, and newline=""
    so line endings are read and written exactly as stored
    (a CRLF file stays CRLF).
    """
    full = resolved if resolved is not None else resolve_path(
        config, path, root)
    text_kwargs = ({} if "b" in mode
                   else {"encoding": "utf-8", "newline": ""})
    if root:
        return open(full, mode, **text_kwargs), full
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
    return os.fdopen(fd, mode, **text_kwargs), full


def _safe_part(value):
    value = str(value or "")
    safe = "".join(c for c in value if c.isalnum() or c in "-_")
    return safe if safe and safe == value else ""


def scoped_config(config, agent, session, root):
    """Per-chat fence: this conversation sandbox + agent workspace.

    A conversation is closed. Without root, tools reach exactly
    agents/<id>/conversations/<session>/ (attachments/, files/)
    and agents/<id>/workspace/ — never another conversation,
    another agent, personality.md or memory.md. Relative paths
    land in files/. Root (token-validated, root-capable agent
    only) lifts the fence. Unknown agent fails closed.
    Returns (config, error).
    """
    agent = _safe_part(agent)
    if not agent:
        return None, "unknown agent"
    definition = None
    for candidate in config.get("agents", []):
        if candidate.get("id") == agent:
            definition = candidate
            break
    agents_dir = config.get("agents_dir") or ""
    home = (definition or {}).get("home_dir") or (
        os.path.join(agents_dir, agent) if agents_dir else "")
    root_capable = bool((definition or {}).get("root_capable"))
    # Agents created at runtime live only on disk: agent.json is
    # their definition, rescanned here so no restart is needed.
    if home and os.path.isdir(home):
        try:
            import json
            with open(os.path.join(home, "agent.json"),
                      encoding="utf-8") as f:
                meta = json.load(f)
            if isinstance(meta, dict):
                root_capable = bool(meta.get("root_capable"))
                definition = definition or {"id": agent}
        except (OSError, ValueError):
            pass
    if definition is None:
        return None, "unknown agent"
    if root and not root_capable:
        return None, "agent is not root_capable"
    scoped = dict(config)
    if root:
        return scoped, None
    session = _safe_part(session)
    dirs = []
    if session:
        sandbox = os.path.join(home, "conversations", session)
        dirs += [os.path.join(sandbox, "files"),
                 os.path.join(sandbox, "attachments")]
    dirs.append(os.path.join(home, "workspace"))
    for directory in dirs:
        os.makedirs(directory, exist_ok=True)
    scoped["allowed_dirs"] = dirs
    return scoped, None
