"""Web tools: search and fetch, no API keys.

Adapted from the old Basalt tool layer
(/srv/ai/basalt/agent-tools/agent_tools.py): DuckDuckGo HTML search
with retries, fetch with tag stripping, and only public internet
addresses are fetched (no LAN, loopback or metadata), with manual
re-validated redirects.
"""
import html
import ipaddress
import re
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) HomeAITools/1.0"
try:
    import certifi
    SSL_CTX = ssl.create_default_context(cafile=certifi.where())
except ImportError:
    SSL_CTX = ssl.create_default_context()


def check_public_url(url):
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("only http(s) URLs are allowed")
    for info in socket.getaddrinfo(parts.hostname, None):
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global:
            raise ValueError(f"refusing non-public address {ip}")
    return url


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch_bytes(url, limit, accept="*/*"):
    opener = urllib.request.build_opener(
        NoRedirect, urllib.request.HTTPSHandler(context=SSL_CTX))
    for _ in range(6):
        check_public_url(url)
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})
        try:
            with opener.open(req, timeout=25) as resp:
                ctype = resp.headers.get_content_type()
                data = resp.read(limit + 1)
                if len(data) > limit:
                    raise ValueError(f"response larger than {limit} bytes")
                return data, ctype, url
        except urllib.error.HTTPError as e:
            if e.code in (301, 302, 303, 307, 308) and e.headers.get("Location"):
                url = urllib.parse.urljoin(url, e.headers["Location"])
                continue
            raise
    raise ValueError("too many redirects")


def web_search(config, root, query):
    # DuckDuckGo intermittently answers 202 from this network, so
    # retry a few times alternating user agents and GET/POST.
    uas = [UA,
           "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
           "(KHTML, like Gecko) Chrome/131.0 Safari/537.36",
           "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0"]
    page = ""
    for i in range(5):
        ua = uas[i % len(uas)]
        if i % 2 == 0:
            req = urllib.request.Request(
                "https://html.duckduckgo.com/html/",
                data=urllib.parse.urlencode({"q": query}).encode(),
                headers={"User-Agent": ua,
                         "Content-Type": "application/x-www-form-urlencoded"})
        else:
            req = urllib.request.Request(
                "https://html.duckduckgo.com/html/?"
                + urllib.parse.urlencode({"q": query}),
                headers={"User-Agent": ua})
        try:
            with urllib.request.urlopen(req, timeout=25, context=SSL_CTX) as resp:
                page = resp.read(2_000_000).decode("utf-8", "replace")
        except Exception:
            page = ""
        if "result__a" in page:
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
        if len(results) >= 8:
            break
    return "\n".join(results) if results else "No results (search engine did not answer)."


def web_fetch(config, root, url):
    data, ctype, final = fetch_bytes(url, 3_000_000, "text/html,application/json,text/plain")
    text = data.decode("utf-8", "replace")
    if "html" in ctype:
        text = re.sub(r"(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", text)
        text = re.sub(r"(?s)<[^>]+>", "\n", text)
        text = html.unescape(text)
        text = re.sub(r"\n\s*\n+", "\n", text).strip()
    return text or "(empty page)"
