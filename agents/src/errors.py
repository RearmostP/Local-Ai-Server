"""Error reporting without leaking internals, and service logging.

Exception text routinely embeds internal URLs, ports and absolute
file paths. That detail belongs in the private server log, never in
a client response or in the session history the client can read
back. Callers log the real error with log_private and return a
generic message; upstream error text that is useful to the brain
(for example a tool's "file not found") goes through sanitize,
which strips URLs and absolute paths but keeps the meaning.
"""
import re
import sys

_URL = re.compile(r"https?://\S+")
# Absolute Unix paths with at least two components, and Windows paths.
_UNIX_PATH = re.compile(r"(?<![\w.])/(?:[\w.\-]+/)+[\w.\-]*")
_WINDOWS_PATH = re.compile(r"[A-Za-z]:\\(?:[\w.\- ]+\\)*[\w.\- ]*")


def log_private(context, error):
    """Full detail to the server log only (stderr, captured to file)."""
    print(f"{context}: {error!r}", file=sys.stderr, flush=True)


def log_info(message):
    """Routine service events, same stream/format as log_private.

    One logging path for the whole service: no bare print() to
    stdout from individual modules.
    """
    print(message, file=sys.stderr, flush=True)


def sanitize(text, limit=300):
    """Upstream error text safe for client, history and brain.

    URLs and absolute paths are replaced, whitespace collapsed, and
    the result capped. Returns "" when nothing useful remains, so
    callers can substitute their own generic message.
    """
    cleaned = _URL.sub("[url]", str(text or ""))
    cleaned = _WINDOWS_PATH.sub("[path]", cleaned)
    cleaned = _UNIX_PATH.sub("[path]", cleaned)
    cleaned = " ".join(cleaned.split())
    if len(cleaned) > limit:
        cleaned = cleaned[:limit].rstrip() + "…"
    return cleaned
