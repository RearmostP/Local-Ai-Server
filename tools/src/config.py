"""Config for the tools service: central three files, validated.

See central_config.py. Validation fails closed at load: an
unknown tool level (a typo such as "roo"), a wrong type or a
non-positive limit stops the service with a clear message
instead of quietly weakening a permission or a cap.

exec_sandbox defaults to true. Setting it false alone does not
drop the sandbox boundary: non-root exec is refused unless
exec_unsandboxed_ack is also explicitly true (see shell.py).
The ack is a separate, deliberate key so that one stray false
cannot silently turn a working-dir check into the only fence.
"""
import os

from central_config import load_central
from permissions import READ_SCOPES, TOOL_PROFILES, VALID_LEVELS

SERVICE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Limits that must be positive integers when present.
POSITIVE_INT_KEYS = (
    "result_limit_chars",
    "exec_timeout_seconds",
    "exec_timeout_max_seconds",
    "exec_output_limit_bytes",
    "edit_max_bytes",
    "web_search_max_bytes",
    "web_fetch_max_bytes",
    "web_timeout_seconds",
    "web_max_redirects",
    "web_search_attempts",
    "web_search_max_results",
)

STRING_KEYS = ("log_file", "internal_token_file", "root_token_file")


def _is_int(value):
    # bool is an int subclass; True is not a limit or a port.
    return isinstance(value, int) and not isinstance(value, bool)


def validate_config(config):
    """Raise ValueError with a clear message on a bad config."""
    if not isinstance(config, dict):
        raise ValueError("config must be a JSON object")

    port = config.get("port", 18113)
    if not _is_int(port) or not 1 <= port <= 65535:
        raise ValueError(f"config port must be 1-65535, got {port!r}")

    dirs = config.get("allowed_dirs", [])
    if not isinstance(dirs, list) or not all(
            isinstance(d, str) and d for d in dirs):
        raise ValueError(
            "config allowed_dirs must be a list of directory paths")

    levels = config.get("tool_levels", {})
    if not isinstance(levels, dict):
        raise ValueError("config tool_levels must be an object")
    for tool_name, level in levels.items():
        if level not in VALID_LEVELS:
            raise ValueError(
                f"config tool_levels[{tool_name!r}] is {level!r}; "
                f"valid levels are {', '.join(VALID_LEVELS)}")

    for key in POSITIVE_INT_KEYS:
        if key in config and (
                not _is_int(config[key]) or config[key] < 1):
            raise ValueError(
                f"config {key} must be a positive integer, "
                f"got {config[key]!r}")

    for key in STRING_KEYS:
        if key in config and not isinstance(config[key], str):
            raise ValueError(f"config {key} must be a string path")

    for key in ("exec_sandbox", "exec_unsandboxed_ack"):
        if key in config and not isinstance(config[key], bool):
            raise ValueError(f"config {key} must be true or false")

    # Sandbox network allowlist: exact hostnames the proxy may
    # CONNECT to on port 443 (see netproxy.py). A malformed
    # entry must stop the service, not widen the door; an
    # empty list is valid and means no network in the sandbox.
    allowlist = config.get("exec_network_allowlist")
    if allowlist is not None:
        import re
        hostname = re.compile(
            r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?"
            r"(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")
        if not isinstance(allowlist, list) or not all(
                isinstance(host, str) and hostname.match(host)
                for host in allowlist):
            raise ValueError(
                "config exec_network_allowlist must be a list "
                "of hostnames")

    # Seed agents' per-agent profile: a typo here must stop the
    # service, not quietly turn a readonly agent standard (or
    # widen its read scope). agent.json overrides are checked
    # per call in permissions.scoped_config, fail closed there.
    agents = config.get("agents", [])
    if not isinstance(agents, list):
        raise ValueError("config agents must be a list")
    for definition in agents:
        if not isinstance(definition, dict) or not definition.get("id"):
            raise ValueError("config agents entries need an id")
        profile = definition.get("tool_profile", "standard")
        if profile not in TOOL_PROFILES:
            raise ValueError(
                f"config agent {definition['id']!r} tool_profile "
                f"is {profile!r}; valid profiles are "
                f"{', '.join(TOOL_PROFILES)}")
        scope = definition.get("read_scope", "sandbox")
        if scope not in READ_SCOPES:
            raise ValueError(
                f"config agent {definition['id']!r} read_scope "
                f"is {scope!r}; valid scopes are "
                f"{', '.join(READ_SCOPES)}")
        if scope == "system" and profile != "readonly":
            raise ValueError(
                f"config agent {definition['id']!r}: read_scope "
                "'system' requires tool_profile 'readonly'")

    return config



def load_config(path=None):
    config = load_central("tools", SERVICE_DIR, path)
    validate_config(config)
    return config
