"""Config for the web service: central three files.

See central_config.py. The CSRF token is re-read from
config/secrets.json on every request (index injection and POST
validation), so rotating it takes effect without a restart; the
browser picks the new one up on page reload. A missing/empty
secret fails closed. Internal/root tokens are read once at
startup and never sent to the browser.
"""
import json
import os

from central_config import load_central

SERVICE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read_csrf_token(config):
    """Current CSRF token, read fresh from secrets.json."""
    path = config.get("_secrets_file")
    if path:
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f).get("csrf_token", "") or ""
        except (OSError, ValueError):
            return ""
    return config.get("_csrf_token") or ""


def load_config(path=None):
    return load_central("web", SERVICE_DIR, path)
