"""One shared check for "is this scraped URL an https link on this site's domain?".

Scraped URLs are untrusted. Python's urlsplit and browsers (WHATWG URL parser) disagree on some
inputs: e.g. `https://evil.com\\@domoplius.lt/` -> urlsplit sees host domoplius.lt, a browser
sees host evil.com. So we reject anything the two parsers might read differently (backslashes,
whitespace/control characters, user:password@) before comparing hosts.
"""

from urllib.parse import urlsplit


def is_https_on_domain(url: str | None, domain: str) -> bool:
    """True only for https URLs whose host is `domain` or a subdomain of it."""
    if not url or "\\" in url or any(ch.isspace() or ord(ch) < 0x20 or ch == "\x7f" for ch in url):
        return False
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        parts.port  # noqa: B018 - raises ValueError for a malformed port
    except ValueError:
        return False
    if parts.scheme != "https" or parts.username is not None or parts.password is not None:
        return False
    domain = domain.lower().rstrip(".")
    host = host.rstrip(".")
    return host == domain or host.endswith("." + domain)
