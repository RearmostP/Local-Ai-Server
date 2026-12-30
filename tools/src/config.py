"""Load and validate config.json that sits next to the service.

Allowed directories, tool levels, limits and the log path all come
from there. No hard-coded paths in code, so the same project runs on
the current server and later on the new NVMe by changing config only.

Validation fails closed at load: an unknown tool level (a typo such
as "roo"), a wrong type or a non-positive limit stops the service
with a clear message instead of quietly weakening a permission or
a cap. server.py additionally checks that every known tool has a
level and no level names an unknown tool.
"""
import json
import os

from permissions import VALID_LEVELS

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

    if "exec_sandbox" in config and not isinstance(
            config["exec_sandbox"], bool):
        raise ValueError("config exec_sandbox must be true or false")

    return config


def load_config(path=None):
    if path is None:
        path = os.path.join(SERVICE_DIR, "config.json")
    with open(path, encoding="utf-8") as f:
        config = json.load(f)
    validate_config(config)
    config["_config_path"] = os.path.abspath(path)
    config["_service_dir"] = SERVICE_DIR
    return config
