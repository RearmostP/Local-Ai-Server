"""Shared-secret tokens between the local services.

Token contract (same in every service): tokens live in
config/secrets.json (mode 600, never in git); legacy token files
are a fallback. Callers send the contents in the
X-Internal-Token / X-Root-Token headers. Comparison is constant
time, and everything fails closed: a missing or empty token file
means no request is authorized and no outgoing call is made.

Files are stat'ed on every use and re-read only when (mtime,
size) changed, so rotating a token still takes effect without a
restart, but a chat with many tool calls does not re-open and
re-parse secrets.json for every single one. A file that
disappears evicts its cache entry and fails closed at once.
"""
import hmac
import json
import os
import threading

SERVICE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

DEFAULTS = {
    "internal_token_file": "../.internal-token",
    "root_token_file": "../.root-token",
}


SECRET_KEYS = {"internal_token_file": "internal_token",
               "root_token_file": "root_token",
               "csrf_token_file": "csrf_token"}

# path -> ((mtime_ns, size), parsed value). Values are the parsed
# secrets dict, or the stripped legacy token text.
_file_cache = {}
_file_cache_lock = threading.Lock()


def _read_cached(path, parse):
    """parse(path) result, cached until the file's mtime/size moves.

    None when the file is missing or unparseable (fail closed);
    failures are not cached, so fixing the file works at once.
    """
    try:
        stat = os.stat(path)
    except OSError:
        with _file_cache_lock:
            _file_cache.pop(path, None)
        return None
    key = (stat.st_mtime_ns, stat.st_size)
    with _file_cache_lock:
        cached = _file_cache.get(path)
        if cached and cached[0] == key:
            return cached[1]
    try:
        value = parse(path)
    except (OSError, ValueError):
        return None
    with _file_cache_lock:
        _file_cache[path] = (key, value)
    return value


def _parse_secrets(path):
    with open(path, encoding="utf-8") as f:
        parsed = json.load(f)
    return parsed if isinstance(parsed, dict) else {}


def _read_secret(config, key):
    """Token from config/secrets.json, or None.

    Stat'ed per check and re-read on change, so rotating
    secrets.json takes effect without a restart.
    """
    path = config.get("_secrets_file")
    if not path:
        return None
    secrets = _read_cached(path, _parse_secrets)
    if not secrets:
        return None
    value = secrets.get(SECRET_KEYS.get(key, ""))
    return value.strip() if isinstance(value, str) and value.strip() else None


def _parse_token_file(path):
    with open(path, encoding="utf-8") as f:
        return f.read().strip()


def read_token(config, key):
    """Contents of the configured token file, or None if unusable."""
    secret = _read_secret(config, key)
    if secret:
        return secret
    path = config.get(key) or DEFAULTS[key]
    if not isinstance(path, str) or not path:
        return None
    if not os.path.isabs(path):
        path = os.path.join(SERVICE_DIR, path)
    return _read_cached(path, _parse_token_file) or None


def internal_token(config):
    return read_token(config, "internal_token_file")


def root_token(config):
    return read_token(config, "root_token_file")


def valid_token(provided, expected):
    """Constant-time check; missing on either side never matches."""
    if not provided or not expected:
        return False
    if not isinstance(provided, str):
        return False
    return hmac.compare_digest(provided.encode("utf-8"),
                               expected.encode("utf-8"))


def internal_headers(config, root=None):
    """Headers for an outgoing call, or None to fail closed.

    The root token is attached only when the caller passes one,
    which happens only after the incoming X-Root-Token validated.
    """
    token = internal_token(config)
    if not token:
        return None
    headers = {"X-Internal-Token": token}
    if root:
        headers["X-Root-Token"] = root
    return headers
