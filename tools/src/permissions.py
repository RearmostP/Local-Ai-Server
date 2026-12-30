"""Permissions, enforced in the tools service, not the agent.

Every call carries the agent name and the root flag from the chat.
The flag alone grants nothing: server.py honors root only when the
X-Root-Token header matches the root token file. Root is a per-chat
switch in the interface, not access to the operating system root
user.

Per-agent tool profile, from config/system.json seed definitions
and/or the agent's own agent.json (precedence below):

  standard   every tool, subject to the global tool levels
  readonly   read_file and list_dir only. write_file, edit_file,
             exec, web_search and web_fetch are refused here,
             root included: the profile is a cap, not a default
             the personality prompt merely asks for. Code Review
             is the readonly agent.

An unknown tool_profile fails closed: scoped_config refuses every
call for that agent instead of guessing a profile.

Per-agent read scope, meaningful only with readonly:

  sandbox    reads stay in the conversation sandbox + the agent's
             own workspace, like every other agent
  system     read_file/list_dir may also read anywhere under the
             system root (config's _root_dir, the parent of
             config/) -- the supported broad-review mode, so a
             code review needs no temporary Root switch and no
             temporary allowed_dirs widening. Sensitive paths
             stay excluded even then (see is_sensitive_path):
             secrets and token files, .env/key material, .git,
             the logs/ and data/ trees, and every agent's
             conversations/, workspace/, memory.md and
             checkpoint.json (its own current sandbox and
             workspace stay reachable as usual).
             read_scope "system" with a non-readonly profile is
             refused (fail closed): broad read is never combined
             with write/exec tools.

Agent definition precedence, the same in both services: a key
present in agents/<id>/agent.json wins over the seed definition
in config/system.json; a key missing from agent.json falls back
to the seed; with neither, the defaults are root_capable false,
tool_profile "standard", read_scope "sandbox". So editing
config/system.json after install does not change a key that
install already wrote into agent.json -- edit agent.json (or
delete the key there) to change an existing agent. The fallback
is also the migration path: an agent folder created before
tool_profile existed has no such key, so the seed's readonly
profile applies to it without touching its folder. An agent.json
that exists but does not parse fails closed instead of silently
falling back to a possibly wider seed definition.

Four global tool levels, from config/system.json:
  always       read, list, web: no path restriction beyond allowed
               dirs for file reads without root
  allowed_dir  write, edit, exec inside an allowed dir
  root         only with the root flag (and its token)
  disabled     never runs, root included; this is how a tool is
               switched off ("root" alone does not disable it)

Levels are a whitelist and fail closed: a missing level or a typo
such as "roo" refuses the call instead of silently opening the
tool. config.py also validates the levels (and the seed agents'
tool_profile/read_scope) at load, and server.py refuses to start
when a level names an unknown tool or a known tool has no level.

Without root, every file path must resolve inside an allowed dir
after resolving ".." and symlinks, so a path cannot escape; the
one widening is a readonly agent's system read scope above, for
reads only -- writes always stay in the sandbox dirs. With root,
allowed_dirs does not apply, except that a readonly profile caps
root too: paths stay inside the sandbox plus its read scope and
sensitive paths stay excluded.

Error messages here are client-safe: they never carry server paths
or the allowed-dirs list. The detailed error goes to the server
log only (see server.py).
"""
import json
import os

VALID_LEVELS = ("always", "allowed_dir", "root", "disabled")

READONLY_TOOLS = frozenset(("read_file", "list_dir"))
TOOL_PROFILES = ("standard", "readonly")
READ_SCOPES = ("sandbox", "system")

# Basenames that are never readable through the broad system read
# scope, wherever they sit under the system root. Source files
# that merely talk about tokens (tokens.py) stay readable: only
# credential material itself is listed.
_SENSITIVE_BASENAMES = frozenset((
    "secrets.json", ".env", "id_rsa", "id_ed25519", "id_ecdsa",
    ".internal-token", ".root-token", ".csrf-token",
    "internal-token", "root-token", "csrf-token",
))
_SENSITIVE_SUFFIXES = (".pem", ".key", ".token", ".ppk", ".p12",
                       ".pfx", "_token.json", "-token.json")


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


def _real_dirs(configured):
    cached = _ALLOWED_DIRS_CACHE.get(configured)
    if cached is None:
        if len(_ALLOWED_DIRS_CACHE) >= 16:
            _ALLOWED_DIRS_CACHE.clear()
        cached = tuple(os.path.realpath(d) for d in configured)
        _ALLOWED_DIRS_CACHE[configured] = cached
    # A copy, so a caller mutating the list cannot poison the cache.
    return list(cached)


def allowed_dirs(config):
    """Dirs this call may write/exec in (the conversation fence)."""
    return _real_dirs(tuple(config.get("allowed_dirs", [])))


def read_allowed_dirs(config):
    """Extra dirs a readonly system-scope agent may read/list.

    Empty for every other agent. Reads only: nothing here is
    writable, and sensitive paths inside stay excluded.
    """
    return _real_dirs(tuple(config.get("read_allowed_dirs", [])))


def inside_dirs(path, dirs):
    return any(path == d or path.startswith(d + os.sep) for d in dirs)


def _sensitive_roots(config):
    """Trees excluded from the broad read scope: logs and data."""
    roots = []
    paths = config.get("_paths") or {}
    for key in ("logs", "data"):
        if paths.get(key):
            roots.append(os.path.realpath(paths[key]))
    log_dir = config.get("_log_dir")
    if log_dir:
        # logs/<service>/ -> the whole logs/ tree, every service.
        roots.append(os.path.realpath(os.path.dirname(log_dir)))
    log_file = config.get("log_file")
    if log_file:
        roots.append(os.path.realpath(os.path.dirname(log_file)))
    return roots


def is_sensitive_path(config, full):
    """True for paths the broad system read scope never exposes.

    `full` must already be a real path. Callers apply this only
    outside the agent's own sandbox dirs, so a file the user
    attached to this conversation stays readable even if it is
    named secrets.json; the exclusion guards the system tree.
    """
    basename = os.path.basename(full)
    if basename in _SENSITIVE_BASENAMES:
        return True
    if basename.startswith(".env.") or basename.startswith("id_rsa"):
        return True
    if basename.startswith("secrets.json") or \
            basename.startswith(".secrets-"):
        return True
    if basename.endswith(_SENSITIVE_SUFFIXES):
        return True
    secrets_file = config.get("_secrets_file")
    if secrets_file and full == os.path.realpath(secrets_file):
        return True
    config_dir = config.get("_config_dir")
    if config_dir and full == os.path.realpath(
            os.path.join(config_dir, "secrets.json")):
        return True
    if ".git" in full.split(os.sep):
        return True
    if inside_dirs(full, _sensitive_roots(config)):
        return True
    agents_dir = config.get("agents_dir")
    if agents_dir:
        agents_real = os.path.realpath(agents_dir)
        if full.startswith(agents_real + os.sep):
            parts = os.path.relpath(full, agents_real).split(os.sep)
            # agents/<id>/conversations/... is a closed sandbox of
            # some conversation (possibly another agent's), and
            # agents/<id>/workspace/ is that agent's private work
            # area; neither is system source code. The current
            # conversation's files/attachments and this agent's
            # own workspace are inside allowed_dirs and never
            # reach this check.
            if len(parts) >= 2 and parts[1] in (
                    "conversations", "workspace"):
                return True
            # Approved memory and its checkpoint snapshot are the
            # agent's private long-term memory, not source code.
            if len(parts) == 2 and parts[1] in (
                    "memory.md", "checkpoint.json"):
                return True
    return False


def _effective_root(config, root):
    """Root lifts the fence, except under a readonly profile cap."""
    return bool(root) and config.get("tool_profile") != "readonly"


def resolve_path(config, path, root, access="write"):
    """Absolute real path, checked against the fence unless root.

    access="read" is the only widening: a readonly agent with
    read_scope "system" may read/list under the system root,
    sensitive paths excluded. The default is "write" (the narrow
    sandbox fence), so a caller that forgets the argument fails
    closed, never wide. Relative paths land in the first allowed
    dir (the conversation's files/); for a system-scope read, a
    relative path that does not exist there but does under the
    system root resolves against the root instead, so
    "agents/API.md" means the system file during a review.
    """
    if not path or not isinstance(path, str):
        raise Rejected("empty path")
    dirs = allowed_dirs(config)
    read_dirs = read_allowed_dirs(config) if access == "read" else []
    if os.path.isabs(path):
        full = os.path.realpath(path)
    else:
        base = dirs[0] if dirs else os.getcwd()
        full = os.path.realpath(os.path.join(base, path))
        if read_dirs and not os.path.exists(full):
            for read_base in read_dirs:
                candidate = os.path.realpath(
                    os.path.join(read_base, path))
                if os.path.exists(candidate):
                    full = candidate
                    break
    if _effective_root(config, root):
        return full
    if inside_dirs(full, dirs):
        return full
    if read_dirs and inside_dirs(full, read_dirs):
        if is_sensitive_path(config, full):
            raise Rejected(
                "path is not readable in this agent's read scope")
        return full
    raise Rejected("path is outside the allowed directories")


def check_level(config, tool_name, root, path=None):
    """Refuse a call the profile or the root flag does not cover.

    The per-agent tool_profile is checked first and caps root:
    a readonly agent cannot write/edit/exec/web even with a valid
    root token. An unknown profile refuses everything. Then the
    global level, fail closed: only the known levels pass, a
    missing or misspelled level refuses the call, and "disabled"
    refuses every call, root included.
    """
    profile = config.get("tool_profile", "standard")
    if profile not in TOOL_PROFILES:
        raise Rejected("agent has an unknown tool profile")
    if profile == "readonly" and tool_name not in READONLY_TOOLS:
        raise Rejected(
            f"tool {tool_name} is disabled for readonly agents")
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
    fd still resolves inside the fence (allowed dirs, or the
    readonly read scope minus sensitive paths for a read mode).
    With root the fence is lifted by design, so this is a plain
    open -- unless the agent is readonly, whose profile caps
    root and keeps the checked open.

    A caller that just resolved this same path passes it as
    `resolved` to skip resolving twice; the O_NOFOLLOW + fd check
    below still guards against a swap since that resolve.

    Text modes are UTF-8 explicitly, so behaviour does not depend
    on the locale the service was started under, and newline=""
    so line endings are read and written exactly as stored
    (a CRLF file stays CRLF).
    """
    access = "write" if any(c in mode for c in "wa+") else "read"
    full = resolved if resolved is not None else resolve_path(
        config, path, root, access=access)
    text_kwargs = ({} if "b" in mode
                   else {"encoding": "utf-8", "newline": ""})
    if _effective_root(config, root):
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
        if inside_dirs(real, allowed_dirs(config)):
            pass
        elif access == "read" and inside_dirs(
                real, read_allowed_dirs(config)) and not \
                is_sensitive_path(config, real):
            pass
        else:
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
    and agents/<id>/workspace/ -- never another conversation,
    another agent, personality.md or memory.md. Relative paths
    land in files/. Root (token-validated, root-capable agent
    only) lifts the fence. Unknown agent fails closed.

    The one widening is a readonly agent with read_scope
    "system" (Code Review): read_file/list_dir may also read the
    system tree, sensitive paths excluded, while every write
    tool is refused by check_level. That is the supported broad
    review mode; no temporary Root, no temporary allowed_dirs.

    Definition precedence: agent.json key present wins over the
    config/system.json seed, missing key falls back to the seed
    (see module docstring). Returns (config, error).
    """
    agent = _safe_part(agent)
    if not agent:
        return None, "unknown agent"
    # A deleted agent stays deleted here too: the tombstone the
    # agents service writes on delete hides even a seed agent,
    # whose definition still exists in config/system.json.
    # A corrupt tombstone fails closed rather than resurrecting
    # an agent David deleted.
    tombstone = os.path.join(config.get("agents_dir") or "",
                             ".deleted-agents.json")
    if os.path.isfile(tombstone):
        try:
            with open(tombstone, encoding="utf-8") as f:
                deleted = json.load(f)
        except (OSError, ValueError):
            return None, "agent definition is invalid"
        if isinstance(deleted, dict):
            deleted = deleted.get("deleted", [])
        if isinstance(deleted, list) and agent in deleted:
            return None, "unknown agent"
    definition = None
    for candidate in config.get("agents", []):
        if candidate.get("id") == agent:
            definition = candidate
            break
    agents_dir = config.get("agents_dir") or ""
    home = (definition or {}).get("home_dir") or (
        os.path.join(agents_dir, agent) if agents_dir else "")
    # Agents created at runtime live only on disk: agent.json is
    # their definition, rescanned here so no restart is needed.
    meta = None
    if home and os.path.isdir(home):
        meta_path = os.path.join(home, "agent.json")
        if os.path.isfile(meta_path):
            try:
                with open(meta_path, encoding="utf-8") as f:
                    meta = json.load(f)
            except (OSError, ValueError):
                return None, "agent definition is invalid"
            if not isinstance(meta, dict):
                return None, "agent definition is invalid"
    if definition is None and meta is None:
        return None, "unknown agent"

    def pick(key, default):
        if meta is not None and key in meta:
            return meta[key]
        if definition is not None and key in definition:
            return definition[key]
        return default

    root_capable = pick("root_capable", False) is True
    tool_profile = pick("tool_profile", "standard")
    read_scope = pick("read_scope", "sandbox")
    if tool_profile not in TOOL_PROFILES:
        return None, "agent has an unknown tool profile"
    if read_scope not in READ_SCOPES:
        return None, "agent has an unknown read scope"
    if read_scope == "system" and tool_profile != "readonly":
        return None, "system read scope requires a readonly agent"
    if root and not root_capable:
        return None, "agent is not root_capable"
    scoped = dict(config)
    scoped["agent_id"] = agent
    scoped["tool_profile"] = tool_profile
    scoped["read_scope"] = read_scope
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
    scoped["read_allowed_dirs"] = []
    if read_scope == "system":
        system_root = config.get("_root_dir")
        if not system_root or not os.path.isdir(system_root):
            return None, "system read scope is not configured"
        scoped["read_allowed_dirs"] = [os.path.realpath(system_root)]
    return scoped, None
