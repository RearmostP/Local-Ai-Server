"""Permissions, enforced in the tools service, not the agent.

Every call carries the agent name and the root flag from the chat.
Root is a per-chat switch in the interface, not access to the
operating system root user.

Three tool levels, from config.json:
  always       read, list, web: no path restriction beyond allowed
               dirs for file reads without root
  allowed_dir  write, edit, exec inside an allowed dir
  root         exec outside an allowed dir

Without root, every file path must resolve inside an allowed dir
after resolving ".." and symlinks, so a path cannot escape. With
root, allowed_dirs does not apply.
"""
import os


class Rejected(Exception):
    """A call the permissions refused. Logged, returned to the brain."""


def allowed_dirs(config):
    return [os.path.realpath(d) for d in config.get("allowed_dirs", [])]


def resolve_path(config, path, root):
    """Absolute real path, checked against allowed dirs unless root."""
    if not path:
        raise Rejected("empty path")
    if os.path.isabs(path):
        full = os.path.realpath(path)
    else:
        base = allowed_dirs(config)[0] if allowed_dirs(config) else os.getcwd()
        full = os.path.realpath(os.path.join(base, path))
    if root:
        return full
    for allowed in allowed_dirs(config):
        if full == allowed or full.startswith(allowed + os.sep):
            return full
    raise Rejected(
        f"path outside allowed dirs without root: {path} "
        f"(allowed: {', '.join(allowed_dirs(config))})")


def check_level(config, tool_name, root, path=None):
    """Refuse a call whose level the root flag does not cover."""
    level = config.get("tool_levels", {}).get(tool_name, "always")
    if level == "root" and not root:
        raise Rejected(f"tool {tool_name} requires root")
    # allowed_dir tools are path-checked by resolve_path; exec gets
    # its working dir checked the same way in shell.py.
    return level
