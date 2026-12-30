"""Shared-secret token files: internal and root.

Tokens live in config/secrets.json (mode 600, never in git), read per check. Legacy per-token files still work as fallback.

Fail closed: a missing, unreadable or empty token file means the
check fails for every request. Tokens are never generated here;
whoever deploys creates the files (mode 600). The file is read on
every check, so rotating a token is replacing the file, no restart.
"""
import hmac
import json
import os

DEFAULTS = {
    "internal_token_file": "../.internal-token",
    "root_token_file": "../.root-token",
}


SECRET_KEYS = {"internal_token_file": "internal_token",
               "root_token_file": "root_token",
               "csrf_token_file": "csrf_token"}


def _read_secret(config, key):
    """Token from config/secrets.json, or None. Read per check,
    so rotating secrets.json takes effect without a restart."""
    path = config.get("_secrets_file")
    if not path:
        return None
    try:
        with open(path, encoding="utf-8") as f:
            value = json.load(f).get(SECRET_KEYS.get(key, ""))
    except (OSError, ValueError):
        return None
    return value.strip() if isinstance(value, str) and value.strip() else None


def token_path(config, key):
    path = config.get(key) or DEFAULTS[key]
    if not os.path.isabs(path):
        path = os.path.join(config.get("_service_dir", "."), path)
    return os.path.normpath(path)


def read_token(config, key):
    """Token text, or None when the file is missing/empty/unreadable."""
    secret = _read_secret(config, key)
    if secret:
        return secret
    try:
        with open(token_path(config, key), encoding="utf-8") as f:
            token = f.read().strip()
    except OSError:
        return None
    return token or None


def check_token(config, key, provided):
    """True only when the file exists and the header matches it.

    Returns None when no token is configured (fail closed, but the
    caller can say so), False on a wrong/missing header.
    """
    expected = read_token(config, key)
    if expected is None:
        return None
    if not provided:
        return False
    return hmac.compare_digest(
        provided.strip().encode("utf-8"), expected.encode("utf-8"))
