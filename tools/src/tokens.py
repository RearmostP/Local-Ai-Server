"""Shared-secret token files: internal and root.

Tokens live in config/secrets.json (mode 600, never in git), read per check. Legacy per-token files still work as fallback.

Fail closed: a missing, unreadable or empty token file means the
check fails for every request. Tokens are never generated here;
whoever deploys creates the files (mode 600). The file is stat'ed
on every check and re-read only when its stamp (mtime, size,
inode) changed, so rotating a token is still just replacing the
file, no restart, without opening and parsing it per request.

Only internal and root tokens belong to this service. There is
no csrf token here; asking for an unknown key is a programming
error and raises ValueError instead of a stray KeyError.
"""
import hmac
import json
import os

DEFAULTS = {
    "internal_token_file": "../.internal-token",
    "root_token_file": "../.root-token",
}


SECRET_KEYS = {"internal_token_file": "internal_token",
               "root_token_file": "root_token"}

# path -> (stamp, parsed value or None). The stamp is checked on
# every call, so rotation is picked up immediately; only the
# open+parse is skipped while the file is unchanged.
_FILE_CACHE = {}


def _require_known_key(key):
    if key not in SECRET_KEYS:
        raise ValueError(
            f"unknown token key {key!r}; "
            f"valid keys are {', '.join(sorted(SECRET_KEYS))}")


def _cached_read(path, parse):
    """parse(file_text) for path, cached by file stamp.

    None when the file is missing/unreadable or parse fails;
    that failure is cached under the same stamp, so a broken
    file is not re-parsed per request, and fixing it (new
    stamp) is picked up on the next check.
    """
    try:
        stat = os.stat(path)
    except OSError:
        _FILE_CACHE.pop(path, None)
        return None
    stamp = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
    cached = _FILE_CACHE.get(path)
    if cached is not None and cached[0] == stamp:
        return cached[1]
    try:
        with open(path, encoding="utf-8") as f:
            value = parse(f.read())
    except (OSError, ValueError):
        value = None
    if len(_FILE_CACHE) >= 16:
        _FILE_CACHE.clear()
    _FILE_CACHE[path] = (stamp, value)
    return value


def _read_secret(config, key):
    """Token from config/secrets.json, or None."""
    _require_known_key(key)
    path = config.get("_secrets_file")
    if not path:
        return None
    secrets = _cached_read(path, json.loads)
    if not isinstance(secrets, dict):
        return None
    value = secrets.get(SECRET_KEYS[key])
    return value.strip() if isinstance(value, str) and value.strip() else None


def token_path(config, key):
    _require_known_key(key)
    path = config.get(key) or DEFAULTS[key]
    if not os.path.isabs(path):
        path = os.path.join(config.get("_service_dir", "."), path)
    return os.path.normpath(path)


def read_token(config, key):
    """Token text, or None when the file is missing/empty/unreadable."""
    _require_known_key(key)
    secret = _read_secret(config, key)
    if secret:
        return secret
    token = _cached_read(token_path(config, key), str.strip)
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
