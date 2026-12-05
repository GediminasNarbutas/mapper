"""Link check: decide from one fetched detail page whether a stored listing is gone (deleted,
expired, sold, rented out). Pure functions, so every rule is testable without a browser.

Conservative on purpose: a wrong "gone" hides a real listing from the owner, while a missed one is
caught by a later check. So only clear signals count, and an unclear page is simply "alive":
  1. HTTP 404 / 410 (the fetcher raises for them; see gone_from_status);
  2. the final URL (after redirects) is no longer this listing's page: the site sent us to a list
     or home page. Per source the rule can be replaced with an optional `is_listing_url`;
  3. the source's own optional `listing_gone(html)`;
  4. generic Lithuanian "ended" markers, looked for ONLY in the <title> and the FIRST <h1>. Not in
     other headings, notices or classes: related-ad cards and hidden status labels (capital.lt
     cards carry a CSS-hidden "Parduota" for every state) would give false verdicts.
"""

import re
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from app.core.urls import is_https_on_domain
from app.scraping.browser import FetchedPage

GONE_STATUSES = frozenset({404, 410})
REDIRECT_REASON = "redirected away from the listing"  # the one verdict that is not a hard signal

# Matched case-insensitively as whole words. "rezervuota" (reserved) is deliberately absent: a
# reserved listing may come back. "parduodamas" (for sale) must never match "parduotas" (sold),
# which the word boundaries make sure of.
_MARKERS = re.compile(
    r"\b(skelbimas nebegalioja|neaktyvus|pasibaigęs|parduota|parduotas|išnuomota|išnuomotas)\b",
    re.IGNORECASE,
)


def gone_from_status(status: int) -> str | None:
    """Reason for an HTTP status that proves the listing is gone, else None (500 etc. prove
    nothing)."""
    return f"HTTP {status}" if status in GONE_STATUSES else None


def _path(url: str) -> str:
    return urlsplit(url).path.rstrip("/").lower()


def _is_listing_url(source: object, final_url: str, listing_url: str, source_id: str) -> bool:
    """Is the page we ended up on still this listing's own page? A source may define
    `is_listing_url(final_url, listing_url, source_id)`; the default accepts a URL that holds the
    listing's id as a whole number (any slug, any query) or has the stored URL's path."""
    own_rule = getattr(source, "is_listing_url", None)
    if own_rule is not None:
        return bool(own_rule(final_url, listing_url, source_id))
    path = urlsplit(final_url).path
    # Digit boundaries only: capital.lt ids sit behind a letter ("...-p357554"), aruodas ids are
    # "1-3346517" (the whole composite must match, so 1-33465170 is another listing).
    if source_id and re.search(rf"(?<!\d){re.escape(source_id)}(?!\d)", path):
        return True
    return _path(final_url) == _path(listing_url)


def _has_post_id(html: str, source_id: str) -> bool:
    """WordPress sites (pajuriobustai) name the post in the body class ("postid-20071"), which
    survives a changed slug."""
    body = re.search(r"<body[^>]*\sclass=[\"']([^\"']*)", html[:200_000], re.IGNORECASE)
    return bool(body and source_id and f"postid-{source_id}" in body.group(1).split())


def _marker_in_page(html: str) -> str | None:
    """An "ended" marker in the title or the first <h1>, else None."""
    soup = BeautifulSoup(html, "html.parser")
    for tag in (soup.find("title"), soup.find("h1")):
        if tag is None:
            continue
        found = _MARKERS.search(tag.get_text(" ", strip=True))
        if found:
            return f"marker: {found.group(1).lower()}"
    return None


def judge(source: object, listing_url: str, source_id: str, page: FetchedPage) -> str | None:
    """Why the listing is gone, or None when it looks alive or the page proves nothing."""
    from_status = gone_from_status(page.status)
    if from_status:
        return from_status
    if not is_https_on_domain(page.url, getattr(source, "domain", "")):
        return None  # sent off the site (error host, proxy): no evidence either way
    if not _on_listing_page(source, listing_url, source_id, page):
        return REDIRECT_REASON
    hook = getattr(source, "listing_gone", None)
    reason = hook(page.html, source_id) if hook is not None else None
    return reason or _marker_in_page(page.html)


def _on_listing_page(source: object, listing_url: str, source_id: str, page: FetchedPage) -> bool:
    return _is_listing_url(source, page.url, listing_url, source_id) or _has_post_id(
        page.html, source_id
    )


def is_alive(source: object, listing_url: str, source_id: str, page: FetchedPage) -> bool:
    """Positive evidence that the listing is alive: a normal answer from the source's own site,
    on the listing's own page. Call it only when `judge` found nothing: a page that proves
    neither (off-site final URL, odd status) is "no verdict", not "alive"."""
    return (
        page.status < 400
        and is_https_on_domain(page.url, getattr(source, "domain", ""))
        and _on_listing_page(source, listing_url, source_id, page)
    )
