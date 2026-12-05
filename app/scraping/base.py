"""Shared scraping types: what a parser produces (RawListing) and what a site module offers
(Source). This Protocol is the one sanctioned abstraction in the scraping code."""

from dataclasses import dataclass
from typing import Literal, Protocol


class NoResults(Exception):
    """Raised by `Source.parse_list` when the site's OWN page says this search has no results
    (e.g. a "nothing found" notice). Not a block and not a markup change: the runner treats it as
    a legitimate empty result. Raise it only for a page you positively recognise; an empty or
    unrecognised page must still raise ValueError (or return no cards), so a soft block is
    never mistaken for "no ads"."""


ListingType = Literal["apartment", "house", "land"]
LISTING_TYPES: tuple[ListingType, ...] = ("apartment", "house", "land")


@dataclass
class RawListing:
    """One listing as a site shows it, already normalized (EUR ints, m2/ares floats)."""

    source: str
    source_id: str
    url: str
    title: str
    type: ListingType
    price_eur: int | None = None
    area_m2: float | None = None  # living / building area
    plot_ares: float | None = None  # 1 are = 100 m2 (land plots and house plots)
    rooms: int | None = None
    address: str | None = None
    lat: float | None = None
    lon: float | None = None
    thumbnail_url: str | None = None
    # Region key (app.core.regions). Set by the runner from the search that found the listing,
    # or derived from the address/coordinates for region-agnostic sources. Parsers leave it None.
    region: str | None = None


class Source(Protocol):
    name: str  # short id used in the DB and settings, e.g. "domoplius"
    domain: str  # e.g. "domoplius.lt"; listing URLs must be on it
    regions: frozenset[str]  # region keys the source can search; others get no URLs
    # Optional `region_agnostic: bool = True` marks a source that crawls one national catalogue
    # without a city filter (ntpulsas). The runner then crawls it ONCE per run (search_urls gets
    # region=None) and assigns each listing's region from its address/coordinates.

    def search_urls(self, types: tuple[ListingType, ...], region: str | None) -> list[str]:
        """First results page per requested type, scoped to the region's city where the site's
        own filters allow it. Types the site cannot serve are skipped; a region the source does
        not cover gives []. Only robots.txt-allowed URL forms may ever be returned."""
        ...

    def parse_list(self, html: str, page_url: str) -> tuple[list[RawListing], str | None, int]:
        """(listings, next page URL or None on the last page, raw card count).

        The raw count is how many listing cards the page showed BEFORE the parser dropped any
        (sold, reserved, rented, no id). The runner treats "0 raw cards but a next page" as a
        soft block, while a page whose cards were all filtered out is simply skipped."""
        ...

    # Optional. Hosts (each also matches its subdomains) thumbnails may be downloaded from.
    # Defaults to `domain` only. Scraped image URLs on any other host are ignored.
    #
    #     image_hosts: tuple[str, ...]

    # Optional. Implement only when list pages lack data the app needs (typically coordinates).
    # The runner checks `hasattr(source, "parse_detail")` and fetches the detail page of a
    # listing only when it has no exact coordinates yet:
    #
    #     def parse_detail(self, html: str, listing: RawListing) -> RawListing: ...

    # Optional, for the link check (app/scraping/linkcheck.py), which opens stored listings to see
    # whether their page is gone. The generic rules (HTTP 404/410, a redirect away from the
    # listing, "skelbimas nebegalioja"/"parduota"/... in the title, headings and notices) need
    # nothing from a source; these two sharpen them for a site that behaves differently:
    #
    #     def is_listing_url(self, final_url: str, listing_url: str, source_id: str) -> bool:
    #         """Is the URL the browser ended on (after redirects) still this listing's page?
    #         The default accepts the listing's id as a whole number in the path, or the stored
    #         URL's own path. Define it when neither holds (ids that never appear in URLs and
    #         canonical URLs that differ from the stored one)."""
    #
    #     def listing_gone(self, html: str, source_id: str) -> str | None:
    #         """A short reason ("sold", "expired") when the site's OWN markup says THIS listing
    #         (source_id) has ended, else None. Look only at status elements that belong to the
    #         listing itself (not related-ad cards), never at the description."""
