"""Load config.json that sits next to the service.

All paths and ports come from there. No hard-coded paths in code,
so the same project runs on the current server and later on the
new NVMe by changing config only.

Secret token files (paths relative to the service dir unless absolute):
  internal_token_file  default ../.internal-token  web -> agents/model-manager
  root_token_file      default ../.root-token      web -> agents, root chats only
  csrf_token_file      default ../.csrf-token      injected into index.html,
                                                    browser sends it back on POST
Internal/root tokens are read once at startup. The CSRF token is
re-read from its file on every request (index injection and POST
validation), so rotating or deleting it takes effect without a
restart; the browser picks the new one up on page reload. A
missing/empty file fails closed (an empty token never validates
and is never sent upstream).
"""
import json
import os

SERVICE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

TOKEN_FILE_DEFAULTS = {
    "internal_token_file": "../.internal-token",
    "root_token_file": "../.root-token",
    "csrf_token_file": "../.csrf-token",
}


def _resolve(path):
    if not os.path.isabs(path):
        path = os.path.join(SERVICE_DIR, path)
    return os.path.normpath(path)


def _read_token(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def read_csrf_token(config):
    """Current CSRF token, read fresh from its file per request."""
    path = config.get("csrf_token_file")
    if path:
        return _read_token(path)
    return config.get("_csrf_token") or ""


def load_config(path=None):
    if path is None:
        path = os.path.join(SERVICE_DIR, "config.json")
    with open(path, encoding="utf-8") as f:
        config = json.load(f)
    config["static_dir"] = _resolve(config.get("static_dir", "."))
    for key, default in TOKEN_FILE_DEFAULTS.items():
        config[key] = _resolve(config.get(key) or default)
        # internal_token_file -> _internal_token, etc. Never sent to the
        # browser except the CSRF token, injected into index.html only.
        config["_" + key[:-len("_file")]] = _read_token(config[key])
    return config
