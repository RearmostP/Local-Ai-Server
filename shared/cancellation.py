"""Server-side cancellation for one in-flight chat request.

The browser gives every chat a random request_id. That id travels
web -> agents -> model-manager -> engine. A stop request for the
same id lands in each service's registry, sets the token, and
closes the HTTP connection that service is currently waiting on.
Closing (and shutting down) the socket is what makes the upstream
stop generating instead of merely hiding the thinking animation
in the browser.

A cancellation can also arrive a moment before the chat itself
reaches a service (the user is faster than the network). Those
are kept as short-lived tombstones: when the chat registers a
moment later it is already cancelled and stops before doing work.
Request ids are single-use random ids, so a tombstone can never
poison a later, unrelated chat.
"""
import http.client
import json
import re
import socket
import threading
import time
from urllib.parse import urlsplit

REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
TOMBSTONE_SECONDS = 120


class CancelledError(Exception):
    """The user stopped this request."""


def valid_request_id(request_id):
    return isinstance(request_id, str) and bool(
        REQUEST_ID_RE.match(request_id))


class CancellationToken:
    """One request's stop flag plus the sockets waiting on it."""

    def __init__(self, request_id, metadata=None):
        self.request_id = request_id
        self.metadata = dict(metadata or {})
        self._event = threading.Event()
        self._closers = set()
        self._lock = threading.Lock()

    @property
    def cancelled(self):
        return self._event.is_set()

    def raise_if_cancelled(self):
        if self.cancelled:
            raise CancelledError("request cancelled")

    def attach_closer(self, closer):
        """Register a callable/object.close() to run on cancel.

        If the token is already cancelled the closer runs now,
        so a socket opened after the stop click is still closed.
        """
        with self._lock:
            if not self.cancelled:
                self._closers.add(closer)
                return
        self._run_closer(closer)

    def detach_closer(self, closer):
        with self._lock:
            self._closers.discard(closer)

    def cancel(self):
        with self._lock:
            if self.cancelled:
                return False
            self._event.set()
            closers = list(self._closers)
            self._closers.clear()
        for closer in closers:
            self._run_closer(closer)
        return True

    @staticmethod
    def _run_closer(closer):
        try:
            if callable(closer):
                closer()
            else:
                closer.close()
        except Exception:
            pass  # already closed is the desired end state


class CancellationRegistry:
    """Active tokens by request_id, plus short-lived tombstones."""

    def __init__(self):
        self._active = {}
        self._tombstones = {}  # request_id -> (token, expires_at)
        self._lock = threading.Lock()

    def _cleanup_locked(self, now=None):
        now = time.monotonic() if now is None else now
        expired = [rid for rid, (_, expires) in self._tombstones.items()
                   if expires <= now]
        for rid in expired:
            self._tombstones.pop(rid, None)

    @staticmethod
    def _metadata_matches(token, metadata):
        if not metadata:
            return True
        return all(token.metadata.get(key) == value
                   for key, value in metadata.items()
                   if value not in (None, ""))

    def register(self, request_id, metadata=None):
        """Token for a starting request; ValueError on a duplicate."""
        if not valid_request_id(request_id):
            raise ValueError("invalid request_id")
        with self._lock:
            self._cleanup_locked()
            if request_id in self._active:
                raise ValueError("request_id already in flight")
            tombstone = self._tombstones.pop(request_id, None)
            if tombstone is not None:
                token = tombstone[0]
                token.metadata.update(metadata or {})
            else:
                token = CancellationToken(request_id, metadata)
            self._active[request_id] = token
            return token

    def clear_tombstones(self):
        """Context reset: forget recorded stops, keep active turns."""
        with self._lock:
            self._tombstones.clear()

    def unregister(self, token):
        if token is None:
            return
        with self._lock:
            if self._active.get(token.request_id) is token:
                self._active.pop(token.request_id, None)

    def cancel(self, request_id, metadata=None):
        """Cancel an active request, or record a tombstone.

        Returns (active_found, recorded). A metadata mismatch on an
        active request records nothing: knowing an id is not enough
        to stop somebody else's session by guessing its owner.
        """
        if not valid_request_id(request_id):
            raise ValueError("invalid request_id")
        with self._lock:
            self._cleanup_locked()
            token = self._active.get(request_id)
            # Capture "was active" under the lock: reading
            # self._active after releasing it races with the
            # turn unregistering, and the report could claim
            # inactive for a request this call just stopped.
            active_found = token is not None
            if token is not None:
                if not self._metadata_matches(token, metadata):
                    return False, False
            else:
                tombstone = self._tombstones.get(request_id)
                if tombstone is not None:
                    token = tombstone[0]
                    if not self._metadata_matches(token, metadata):
                        return False, False
                else:
                    token = CancellationToken(request_id, metadata)
                    self._tombstones[request_id] = (
                        token, time.monotonic() + TOMBSTONE_SECONDS)
        token.cancel()
        return active_found, True


def _close_connection(connection):
    """Shutdown then close: shutdown is what wakes a blocked read
    in another thread and tells the engine the client is gone."""
    try:
        sock = connection.sock
        if sock is not None:
            sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    try:
        connection.close()
    except Exception:
        pass


def cancellable_json_request(method, url, payload=None, headers=None,
                             timeout=30, token=None):
    """JSON HTTP request that a CancellationToken can interrupt.

    Returns (status, parsed_json). HTTP error statuses are data,
    not exceptions, matching how the services already treat
    upstream errors. Raises CancelledError when stopped, and the
    usual socket/timeout errors otherwise.
    """
    if token is not None:
        token.raise_if_cancelled()
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("unsupported upstream URL")
    connection_class = (http.client.HTTPSConnection
                        if parts.scheme == "https"
                        else http.client.HTTPConnection)
    connection = connection_class(parts.hostname, parts.port,
                                  timeout=timeout)
    closer = lambda: _close_connection(connection)  # noqa: E731
    body = None
    request_headers = dict(headers or {})
    request_headers.setdefault("Accept", "application/json")
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode()
        request_headers.setdefault("Content-Type", "application/json")
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    try:
        connection.connect()
        if token is not None:
            token.attach_closer(closer)
            token.raise_if_cancelled()
        connection.request(method, path, body=body,
                           headers=request_headers)
        response = connection.getresponse()
        raw = response.read()
        status = response.status
        if token is not None:
            token.raise_if_cancelled()
        try:
            data = json.loads(raw or b"{}")
        except ValueError:
            data = {"error": f"upstream HTTP {status}"}
        if not isinstance(data, dict):
            data = {"error": "upstream returned a non-object"}
        return status, data
    except CancelledError:
        raise
    except Exception:
        if token is not None and token.cancelled:
            raise CancelledError("request cancelled") from None
        raise
    finally:
        if token is not None:
            token.detach_closer(closer)
        _close_connection(connection)


def cancellable_stream_request(method, url, payload=None, headers=None,
                               timeout=30, token=None, on_line=None):
    """Streaming HTTP request, one response line at a time.

    on_line(bytes) is called for every line as it arrives (SSE
    from an engine or the next service), so the caller can
    forward each token immediately instead of waiting for the
    whole answer. timeout is socket inactivity, not total time:
    a long generation that keeps emitting tokens is fine, a
    silent upstream is not. Returns (status, error_body): on a
    non-200 the body is read whole (capped) and returned for the
    caller's private log, and on_line is never called. Raises
    CancelledError when stopped; cancelling closes the socket,
    which is what stops the engine mid-generation.
    """
    if token is not None:
        token.raise_if_cancelled()
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("unsupported upstream URL")
    connection_class = (http.client.HTTPSConnection
                        if parts.scheme == "https"
                        else http.client.HTTPConnection)
    connection = connection_class(parts.hostname, parts.port,
                                  timeout=timeout)
    closer = lambda: _close_connection(connection)  # noqa: E731
    body = None
    request_headers = dict(headers or {})
    request_headers.setdefault("Accept", "text/event-stream")
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode()
        request_headers.setdefault("Content-Type", "application/json")
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    try:
        connection.connect()
        if token is not None:
            token.attach_closer(closer)
            token.raise_if_cancelled()
        connection.request(method, path, body=body,
                           headers=request_headers)
        response = connection.getresponse()
        status = response.status
        if status != 200:
            raw = response.read(65536)
            if token is not None:
                token.raise_if_cancelled()
            return status, raw
        while True:
            if token is not None:
                token.raise_if_cancelled()
            line = response.readline()
            if not line:
                break
            if on_line is not None:
                on_line(line)
        if token is not None:
            token.raise_if_cancelled()
        return status, None
    except CancelledError:
        raise
    except Exception:
        if token is not None and token.cancelled:
            raise CancelledError("request cancelled") from None
        raise
    finally:
        if token is not None:
            token.detach_closer(closer)
        _close_connection(connection)
