"""Allowlist network proxy for the exec sandbox.

The sandbox has its own network namespace with no route out, so
a command inside cannot reach the internet at all by itself.
The one door is this proxy: it listens on a Unix socket that is
bound into the sandbox, a tiny forwarder inside re-exposes it
as 127.0.0.1:3128, and https_proxy points there. git and curl
then ask the proxy to CONNECT to a host; only allowlisted
hosts on port 443 are connected, everything else gets 403.
DNS is resolved here, outside the sandbox, never inside, and
only public addresses are dialed.

Why a proxy and not opening the network namespace: opening it
would give the sandbox the whole internet (and the LAN). The
allowlist is the boundary David approved: package registries
only (GitHub, PyPI, crates.io, Maven Central, Google Maven,
Gradle, JetBrains), so `git clone`, `pip install`,
`cargo test` and Gradle/Kotlin builds work without Root,
nothing else does.

Plain http:// proxy requests to allowlisted hosts on port 80
are forwarded too (redirects); the request line is rewritten
to origin form. No other method/host/port combination passes.
"""
import ipaddress
import os
import selectors
import shutil
import socket
import sys
import tempfile
import threading
from urllib.parse import urlsplit

# Registry hosts builds need: GitHub (clone/raw/API/archives),
# PyPI (index/files), crates.io (index/static), Maven Central,
# Google Maven (AndroidX), Gradle (plugins/distributions),
# JetBrains (Kotlin/Compose artifacts and downloads).
# Config can override with
# exec_network_allowlist; an empty list means no network.
DEFAULT_ALLOWLIST = (
    "github.com",
    "raw.githubusercontent.com",
    "api.github.com",
    "codeload.github.com",
    "pypi.org",
    "files.pythonhosted.org",
    "crates.io",
    "index.crates.io",
    "static.crates.io",
    "repo.maven.apache.org",
    "repo1.maven.org",
    "dl.google.com",
    "maven.google.com",
    "plugins.gradle.org",
    "plugins-artifacts.gradle.org",
    "services.gradle.org",
    "downloads.gradle.org",
    "packages.jetbrains.team",
    "maven.pkg.jetbrains.space",
    "download.jetbrains.com",
)

MAX_HEADER_BYTES = 65536
MAX_CONNECTIONS = 32
RELAY_IDLE_SECONDS = 300


def _public_addresses(host, port):
    """Resolve host outside the sandbox; public IPs only."""
    infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    addresses = []
    for family, _type, _proto, _name, sockaddr in infos:
        ip = ipaddress.ip_address(sockaddr[0])
        if (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_multicast or ip.is_reserved
                or ip.is_unspecified):
            continue
        addresses.append((family, sockaddr))
    return addresses


def _connect(host, port):
    last_error = None
    for family, sockaddr in _public_addresses(host, port):
        sock = socket.socket(family, socket.SOCK_STREAM)
        sock.settimeout(20)
        try:
            sock.connect(sockaddr)
            sock.settimeout(None)
            return sock
        except OSError as exc:
            last_error = exc
            sock.close()
    raise last_error or OSError(f"no public address for {host}")


def _relay(left, right):
    """Copy both ways until either side closes or goes idle."""
    selector = selectors.DefaultSelector()
    for sock in (left, right):
        sock.setblocking(False)
        selector.register(sock, selectors.EVENT_READ)
    peers = {left: right, right: left}
    try:
        while selector.get_map():
            events = selector.select(timeout=RELAY_IDLE_SECONDS)
            if not events:
                break
            for key, _ in events:
                try:
                    data = key.fileobj.recv(65536)
                except (BlockingIOError, InterruptedError):
                    continue
                except OSError:
                    return
                if not data:
                    return
                try:
                    peers[key.fileobj].sendall(data)
                except OSError:
                    return
    finally:
        selector.close()


class AllowlistProxy:
    """One proxy per exec call, on a Unix socket in a temp dir.

    The temp dir is bound into the sandbox; stop() removes it.
    Threads are daemons so a stuck connection never blocks the
    tools service from answering or shutting down.
    """

    def __init__(self, allowlist):
        self.allowlist = {host.lower() for host in allowlist}
        self.dir = None
        self.socket_path = None
        self._listener = None
        self._thread = None
        self._slots = threading.BoundedSemaphore(MAX_CONNECTIONS)

    def start(self):
        self.dir = tempfile.mkdtemp(prefix="github-proxy-")
        # The forwarder script rides along inside the bound dir,
        # so one bind brings both socket and forwarder in.
        forwarder = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "proxy_forwarder.py")
        shutil.copyfile(forwarder,
                        os.path.join(self.dir, "forwarder.py"))
        os.chmod(os.path.join(self.dir, "forwarder.py"), 0o644)
        self.socket_path = os.path.join(self.dir, "proxy.sock")
        self._listener = socket.socket(socket.AF_UNIX,
                                       socket.SOCK_STREAM)
        self._listener.bind(self.socket_path)
        os.chmod(self.socket_path, 0o666)
        self._listener.listen(16)
        self._thread = threading.Thread(target=self._accept_loop,
                                        daemon=True)
        self._thread.start()
        return self

    def stop(self):
        if self._listener is not None:
            try:
                self._listener.close()
            except OSError:
                pass
            self._listener = None
        if self.dir:
            shutil.rmtree(self.dir, ignore_errors=True)
            self.dir = None

    def _accept_loop(self):
        while True:
            try:
                client, _ = self._listener.accept()
            except OSError:
                return  # listener closed by stop()
            if not self._slots.acquire(blocking=False):
                client.close()
                continue
            threading.Thread(target=self._handle_guarded,
                             args=(client,), daemon=True).start()

    def _handle_guarded(self, client):
        try:
            self._handle(client)
        except Exception as exc:  # never take the service down
            print(f"github-proxy: {exc}", file=sys.stderr,
                  flush=True)
        finally:
            self._slots.release()
            try:
                client.close()
            except OSError:
                pass

    def _read_headers(self, client):
        data = b""
        client.settimeout(30)
        while b"\r\n\r\n" not in data:
            chunk = client.recv(16384)
            if not chunk:
                return None, b""
            data += chunk
            if len(data) > MAX_HEADER_BYTES:
                return None, b""
        head, _, rest = data.partition(b"\r\n\r\n")
        client.settimeout(None)
        return head, rest

    def _deny(self, client, host):
        print(f"github-proxy: blocked {host}", file=sys.stderr,
              flush=True)
        client.sendall(b"HTTP/1.1 403 Forbidden\r\n"
                       b"Content-Length: 0\r\n\r\n")

    def _handle(self, client):
        head, rest = self._read_headers(client)
        if head is None:
            return
        lines = head.decode("iso-8859-1").split("\r\n")
        parts = lines[0].split(" ")
        if len(parts) != 3:
            self._deny(client, lines[0][:80])
            return
        method, target, version = parts
        if method.upper() == "CONNECT":
            host, _, port_text = target.rpartition(":")
            host = host.strip("[]").lower()
            port = int(port_text) if port_text.isdigit() else 0
            if host not in self.allowlist or port != 443:
                self._deny(client, f"{host}:{port}")
                return
            upstream = _connect(host, port)
            try:
                client.sendall(
                    b"HTTP/1.1 200 Connection Established\r\n\r\n")
                if rest:
                    upstream.sendall(rest)
                _relay(client, upstream)
            finally:
                upstream.close()
            return
        # Plain http:// proxy form: GET http://host/path ...
        split = urlsplit(target)
        host = (split.hostname or "").lower()
        port = split.port or 80
        if (split.scheme != "http" or host not in self.allowlist
                or port != 80):
            self._deny(client, f"{host}:{port}")
            return
        path = split.path or "/"
        if split.query:
            path += "?" + split.query
        headers = [line for line in lines[1:]
                   if not line.lower().startswith(
                       ("proxy-connection:", "proxy-authorization:"))]
        request = "\r\n".join(
            [f"{method} {path} {version}"] + headers) + "\r\n\r\n"
        upstream = _connect(host, port)
        try:
            upstream.sendall(request.encode("iso-8859-1") + rest)
            _relay(client, upstream)
        finally:
            upstream.close()
