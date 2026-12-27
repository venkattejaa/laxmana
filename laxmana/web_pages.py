"""Reads one public web page as text. Never reaches this computer or the home network."""

import ipaddress
import re
import socket
import time
from html.parser import HTMLParser
from urllib.parse import quote_plus, urljoin, urlsplit

import httpx

MAX_BYTES = 2_000_000
SECONDS = 20


class Refused(Exception):
    pass


def check_url(args) -> str | None:
    try:
        u = urlsplit(args["url"])
        ok = (u.scheme in ("http", "https") and u.hostname and "@" not in u.netloc and u.port in (None, 80, 443)
              and not re.search(r"[\s\x00-\x1f\\]", args["url"]))
    except ValueError:
        ok = False
    return None if ok else "url must be a normal http or https address"


def check_link(args) -> str | None:
    """For links that the browser opens. They may lead into the home network, for example to a router's page."""
    ok = re.fullmatch(r"https?://[^\s/?#@\"<>\\^`{|}]+([/?#][^\s\"<>\\^`{|}]*)?", args["url"]) and args["url"].isprintable()
    return None if ok else "url must be a normal http or https link, with special characters written like %20"


NAT64 = ipaddress.ip_network("64:ff9b::/96")  # how some mobile networks reach an IPv4 address, which is in the last part


def _public_ip(host: str, port: int) -> str:
    try:
        found = {i[4][0] for i in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)}
    except (socket.gaierror, UnicodeError):
        raise Refused("that site could not be found") from None
    for text in found:
        ip = ipaddress.ip_address(text.split("%")[0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if ip in NAT64:
            ip = ipaddress.ip_address(int(ip) & 0xFFFFFFFF)
        if not ip.is_global or ip.is_multicast or (ip.version == 6 and int(ip) < 2**32):
            raise Refused("that address is inside this computer or a private network")
    return sorted(found, key=lambda t: ":" in t)[0]  # IPv4 first


def _same_site(a: str, b: str) -> bool:
    return a.lower().removeprefix("www.") == b.lower().removeprefix("www.")


def fetch(url: str, cancel, transport=None) -> tuple[str, str, str]:
    """Returns (final address, content type, text)."""
    first, end = urlsplit(url).hostname, time.monotonic() + SECONDS
    # No proxy settings or cookies from the computer are used.
    with httpx.Client(timeout=10, trust_env=False, transport=transport) as client:
        for _ in range(5):
            if check_url({"url": url}):
                raise Refused("the page redirects to an address that isn't allowed")
            u = urlsplit(url)
            if not _same_site(u.hostname, first):
                raise Refused(f"the page redirects to another site: {url}. Ask to read that address instead")
            # Connect to the exact address that was checked, so a second lookup can't give a different one.
            ip = _public_ip(u.hostname, u.port or (443 if u.scheme == "https" else 80))
            target = httpx.URL(url).copy_with(host=ip, fragment=None)
            headers = {"Host": u.netloc.encode("idna").decode() if not u.netloc.isascii() else u.netloc,
                       "User-Agent": "Mozilla/5.0 (compatible; personal assistant)", "Accept": "text/html,text/plain,application/json"}
            sni = {"sni_hostname": u.hostname.encode("idna").decode() if not u.hostname.isascii() else u.hostname}
            with client.stream("GET", target, headers=headers, extensions=sni) as r:
                if r.is_redirect:
                    url = urljoin(url, r.headers.get("location", ""))
                    continue
                if r.status_code != 200:
                    raise Refused(f"the site answered {r.status_code}")
                kind = r.headers.get("content-type", "").split(";")[0].strip().lower()
                if not (kind.startswith("text/") or kind in ("application/json", "application/xhtml+xml", "application/xml")):
                    raise Refused(f"not a text page ({kind or 'unknown type'})")
                body = b""
                for chunk in r.iter_bytes():
                    body += chunk
                    if cancel.is_set() or time.monotonic() > end:
                        raise Refused("stopped: the page took too long")
                    if len(body) > MAX_BYTES:
                        break
                return url, kind, body[:MAX_BYTES].decode(r.charset_encoding or "utf-8", "replace")
    raise Refused("too many redirects")


class _Text(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "template", "iframe"}
    BREAK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "pre", "title"}

    def __init__(self, base: str):
        super().__init__()
        self.base, self.parts, self.links, self.title, self.skip, self.in_title = base, [], [], "", 0, False

    def handle_starttag(self, tag, attrs):
        self.skip += tag in self.SKIP
        self.in_title = tag == "title"
        if tag in self.BREAK:
            self.parts.append("\n")
        href = dict(attrs).get("href")
        if tag == "a" and href and len(self.links) < 40:
            link = urljoin(self.base, href)
            if link.startswith("http") and link not in self.links:
                self.links.append(link)

    def handle_startendtag(self, tag, attrs):
        if tag not in self.SKIP:  # <svg/> has no end tag to undo the count
            self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        if tag in self.BREAK:
            self.parts.append("\n")
        if tag == "title":
            self.in_title = False

    def handle_data(self, data):
        if self.in_title and not self.skip:
            self.title += data
        elif not self.skip:
            self.parts.append(data)


def read_web_page(args, settings, cancel, transport=None):
    try:
        url, kind, text = fetch(args["url"], cancel, transport)
    except Refused as e:
        return {"ok": False, "error": str(e)}
    except httpx.HTTPError as e:
        return {"ok": False, "error": f"could not read the page ({type(e).__name__})"}
    if "html" not in kind:
        return {"ok": True, "url": url, "text": text}
    page = _Text(url)
    page.feed(text)
    lines = (re.sub(r"\s+", " ", line).strip() for line in "".join(page.parts).split("\n"))
    return {"ok": True, "url": url, "title": page.title.strip(), "text": "\n".join(line for line in lines if line),
            "links": page.links}


def find_video(query: str, cancel) -> str:
    """The first YouTube result, or the results page if none can be read."""
    search = "https://www.youtube.com/results?search_query=" + quote_plus(query)
    try:
        found = re.search(r'"videoId":"([\w-]{11})"', fetch(search, cancel)[2])
    except (Refused, httpx.HTTPError):
        found = None
    return f"https://www.youtube.com/watch?v={found.group(1)}" if found else search
