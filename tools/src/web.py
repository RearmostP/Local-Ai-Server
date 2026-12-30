"""Web tools: search and fetch, no API keys.

Adapted from the old Basalt tool layer
(/srv/ai/basalt/agent-tools/agent_tools.py): DuckDuckGo HTML search
with retries, fetch with tag stripping, and only public internet
addresses are fetched (no LAN, loopback or metadata), with manual
re-validated redirects.

DNS rebinding: the hostname is resolved once, every answer must be
a public address, and the TCP connection is made to that validated
IP directly -- there is no second resolution for an attacker DNS
to answer differently. For HTTPS the TLS handshake still uses the
original hostname as SNI and for certificate verification, and the
Host header carries the original hostname, so virtual hosting and
cert checks behave exactly as with a normal connection; only the
address dialed is pinned. Each redirect hop is resolved, validated
and pinned again from scratch.

web_search distinguishes "the engine answered and found nothing"
from "the engine did not answer": failures are logged to stderr
per attempt and raised as an error after the retries, never
returned as a fake "No results" the brain would read as fact.
"""
import html
import http.client
import ipaddress
import re
import socket
import ssl
import sys
import urllib.parse

from permissions import ToolError

# Defaults for the web limits; system.json overrides each one, so
# tuning them never needs a code change.
DEFAULT_SEARCH_MAX_BYTES = 2_000_000
DEFAULT_FETCH_MAX_BYTES = 3_000_000
DEFAULT_TIMEOUT_SECONDS = 25
DEFAULT_MAX_REDIRECTS = 5
DEFAULT_SEARCH_ATTEMPTS = 5
DEFAULT_SEARCH_MAX_RESULTS = 8

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) HomeAITools/1.0"
try:
    import certifi
    SSL_CTX = ssl.create_default_context(cafile=certifi.where())
except ImportError:
    SSL_CTX = ssl.create_default_context()


def _resolve_public(hostname, port):
    """Resolve once; refuse unless every answer is a public IP.

    Returns the first validated IP to dial.
    """
    try:
        literal = ipaddress.ip_address(hostname)
    except ValueError:
        literal = None
    if literal is not None:
        if not literal.is_global:
            raise ToolError("refusing to fetch a non-public address")
        return str(literal)
    infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    if not infos:
        raise ToolError("cannot resolve the host")
    addresses = []
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global:
            raise ToolError("refusing to fetch a non-public address")
        addresses.append(str(ip))
    return addresses[0]


def _split_url(url):
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ToolError("only http(s) URLs are allowed")
    if parts.username or parts.password:
        raise ToolError("URLs with credentials are not allowed")
    try:
        _ = parts.port  # raises ValueError on a bad port
    except ValueError:
        raise ToolError("bad port in URL")
    return parts


def _host_header(parts):
    host = parts.hostname
    if ":" in host:  # IPv6 literal
        host = f"[{host}]"
    else:
        host = host.encode("idna").decode("ascii")
    default_port = 443 if parts.scheme == "https" else 80
    if parts.port and parts.port != default_port:
        host = f"{host}:{parts.port}"
    return host


def _open_pinned(parts, ip, timeout):
    """TCP to the validated IP; TLS with the real hostname as SNI."""
    port = parts.port or (443 if parts.scheme == "https" else 80)
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect((ip, port))
        if parts.scheme == "https":
            server_hostname = parts.hostname.encode("idna").decode("ascii") \
                if ":" not in parts.hostname else parts.hostname
            sock = SSL_CTX.wrap_socket(
                sock, server_hostname=server_hostname)
    except Exception:
        sock.close()
        raise
    return sock


def _config_limit(config, key, default):
    """Positive integer limit from config, default when unusable.

    config.py already rejects bad values at load; this keeps the
    tools working with a config that simply omits the key.
    """
    try:
        value = int(config.get(key, default))
    except (TypeError, ValueError):
        return default
    return max(1, value)


def _fetch_once(url, limit, accept, data=None, extra_headers=None,
                timeout=DEFAULT_TIMEOUT_SECONDS):
    """One request, no redirect following.

    Returns (status, headers_dict_lowercase, body_bytes).
    """
    parts = _split_url(url)
    port = parts.port or (443 if parts.scheme == "https" else 80)
    ip = _resolve_public(parts.hostname, port)
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    headers = {
        "Host": _host_header(parts),
        "User-Agent": UA,
        "Accept": accept,
        "Accept-Encoding": "identity",
        "Connection": "close",
    }
    if extra_headers:
        headers.update(extra_headers)
    sock = _open_pinned(parts, ip, timeout=timeout)
    try:
        connection = http.client.HTTPConnection(
            parts.hostname, port, timeout=timeout)
        connection.sock = sock
        method = "POST" if data is not None else "GET"
        connection.request(method, path, body=data, headers=headers)
        response = connection.getresponse()
        body = b""
        while len(body) <= limit:
            chunk = response.read(min(65536, limit + 1 - len(body)))
            if not chunk:
                break
            body += chunk
        if len(body) > limit:
            raise ToolError(f"response larger than {limit} bytes")
        response_headers = {
            key.lower(): value for key, value in response.getheaders()}
        return response.status, response_headers, body
    finally:
        sock.close()


def fetch_bytes(url, limit, accept="*/*", data=None, extra_headers=None,
                timeout=DEFAULT_TIMEOUT_SECONDS,
                max_redirects=DEFAULT_MAX_REDIRECTS):
    # One initial request plus up to max_redirects followed hops;
    # every hop is resolved, validated and pinned again.
    for _ in range(max_redirects + 1):
        status, headers, body = _fetch_once(
            url, limit, accept, data=data,
            extra_headers=extra_headers, timeout=timeout)
        if status in (301, 302, 303, 307, 308) and headers.get("location"):
            url = urllib.parse.urljoin(url, headers["location"])
            if status == 303:
                data = None
            continue
        if status >= 400:
            raise ToolError(f"HTTP {status}")
        ctype = headers.get("content-type", "").split(";")[0].strip()
        return body, ctype, url
    raise ToolError("too many redirects")


def _no_results_page(page):
    """True when the engine answered and explicitly found nothing.

    DuckDuckGo's HTML page says so in words; a block/challenge
    page (the intermittent 202) contains neither results nor
    this text, which is how the two are told apart.
    """
    lowered = page.lower()
    return "no results" in lowered or "no-result" in lowered


def web_search(config, root, query):
    # DuckDuckGo intermittently answers 202 from this network, so
    # retry a few times alternating user agents and GET/POST. The
    # fixed host goes through the same pinned fetch as web_fetch.
    uas = [UA,
           "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
           "(KHTML, like Gecko) Chrome/131.0 Safari/537.36",
           "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0"]
    limit = _config_limit(
        config, "web_search_max_bytes", DEFAULT_SEARCH_MAX_BYTES)
    timeout = _config_limit(
        config, "web_timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
    max_redirects = _config_limit(
        config, "web_max_redirects", DEFAULT_MAX_REDIRECTS)
    attempts = _config_limit(
        config, "web_search_attempts", DEFAULT_SEARCH_ATTEMPTS)
    max_results = _config_limit(
        config, "web_search_max_results", DEFAULT_SEARCH_MAX_RESULTS)
    page = ""
    last_error = None
    engine_answered = False
    for i in range(attempts):
        headers = {"User-Agent": uas[i % len(uas)]}
        try:
            if i % 2 == 0:
                data, _, _ = fetch_bytes(
                    "https://html.duckduckgo.com/html/", limit,
                    "text/html",
                    data=urllib.parse.urlencode({"q": query}).encode(),
                    extra_headers={
                        **headers,
                        "Content-Type":
                            "application/x-www-form-urlencoded"},
                    timeout=timeout, max_redirects=max_redirects)
            else:
                data, _, _ = fetch_bytes(
                    "https://html.duckduckgo.com/html/?"
                    + urllib.parse.urlencode({"q": query}),
                    limit, "text/html", extra_headers=headers,
                    timeout=timeout, max_redirects=max_redirects)
            page = data.decode("utf-8", "replace")
            engine_answered = True
        except Exception as error:
            # Logged, not swallowed: DNS down, a bad config or a
            # timeout must not come back as "No results".
            last_error = error
            page = ""
            print(f"web_search attempt {i + 1}/{attempts} failed: "
                  f"{type(error).__name__}: {error}",
                  file=sys.stderr, flush=True)
        if "result__a" in page or _no_results_page(page):
            break
    results = []
    for m in re.finditer(
            r'class="result__a" href="([^"]+)"[^>]*>(.*?)</a>.*?'
            r'class="result__snippet"[^>]*>(.*?)</a>', page, re.S):
        link = html.unescape(m.group(1))
        qs = urllib.parse.parse_qs(urllib.parse.urlsplit(link).query)
        if "uddg" in qs:
            link = qs["uddg"][0]
        title = html.unescape(re.sub(r"<[^>]+>", "", m.group(2))).strip()
        snippet = html.unescape(re.sub(r"<[^>]+>", "", m.group(3))).strip()
        results.append(f"- {title}\n  {link}\n  {snippet}")
        if len(results) >= max_results:
            break
    if results:
        return "\n".join(results)
    if _no_results_page(page):
        return "No results for this query."
    if not engine_answered and last_error is not None:
        # Every attempt failed. Surface it: ToolError messages are
        # written client-safe (HTTP status, refusal reason); any
        # other exception keeps its type so server.py can map it
        # to a generic kind and log the detail.
        if isinstance(last_error, ToolError):
            raise ToolError(
                f"web search failed: {last_error}") from last_error
        raise last_error
    # The engine answered but with neither results nor a
    # no-results page: a block/challenge page or changed markup.
    # That is a tool failure, not an empty answer.
    raise ToolError(
        "web search failed: search engine returned no usable "
        "results (blocked or page format changed)")


def web_fetch(config, root, url):
    limit = _config_limit(
        config, "web_fetch_max_bytes", DEFAULT_FETCH_MAX_BYTES)
    timeout = _config_limit(
        config, "web_timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
    max_redirects = _config_limit(
        config, "web_max_redirects", DEFAULT_MAX_REDIRECTS)
    data, ctype, final = fetch_bytes(
        url, limit, "text/html,application/json,text/plain",
        timeout=timeout, max_redirects=max_redirects)
    text = data.decode("utf-8", "replace")
    if "html" in ctype:
        text = re.sub(r"(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", text)
        text = re.sub(r"(?s)<[^>]+>", "\n", text)
        text = html.unescape(text)
        text = re.sub(r"\n\s*\n+", "\n", text).strip()
    return text or "(empty page)"
