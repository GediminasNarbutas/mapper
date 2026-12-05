"""Runs one scrape across all enabled sources and records the outcome.

Everything here executes in ONE worker thread (see start_background): it owns its own SQLite
connection (WAL lets it write while the API reads) and its own Playwright browser.

Per source, sequentially: fetch search pages -> parse -> (detail page for coordinates, only if
needed) -> geocode -> upsert -> thumbnail, then (after the source's last job) the link check: a few
stored listings are opened to see whether their page is gone. A failing or blocked source is
recorded and the remaining sources still run.
"""

import json
import logging
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.core.dedupe import link_strength
from app.core.geo import Ring, point_in_polygon, validate_polygon
from app.core.notify import Notifier
from app.core.regions import REGIONS, geocode_box, nearest_region, region_of_text
from app.core.urls import is_https_on_domain
from app.db import repo
from app.db.connection import connect, migrate
from app.scraping import captcha, linkcheck
from app.scraping.base import LISTING_TYPES, NoResults, RawListing, Source
from app.scraping.browser import BrowserFetcher, FetchError, SiteBlocked
from app.scraping.display import virtual_display
from app.scraping.geocode import USER_AGENT, Geocoder
from app.settings import Settings

logger = logging.getLogger(__name__)

# A listing must be missing from this many consecutive successful runs to count as removed.
MISS_LIMIT = 2
THUMBNAIL_MAX_BYTES = 2 * 1024 * 1024
THUMBNAIL_DEADLINE_S = 20.0  # wall-clock cap per image; a slow trickle must not stall the run
THUMBNAIL_EXTENSIONS = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "image/gif": "gif",
    "image/avif": "avif",
}
_SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,100}$")  # becomes part of a file name
ERROR_MAX_CHARS = 300
# A listing whose detail page gave no exact coordinates is looked at again after this long
# (not daily: most such pages never will, and each load costs 3-6 s of politeness delay).
DETAIL_REFETCH_AFTER = timedelta(days=7)
# Fields a page may omit one day without the listing having lost them.
_KEEP_IF_MISSING = ("price", "area_m2", "plot_ares", "rooms", "address")

# Fields compared to decide whether an existing listing was "updated".
_TRACKED = (
    "url", "title", "type", "price", "area_m2", "plot_ares", "rooms", "address", "lat", "lon",
)  # fmt: skip


@dataclass
class ListingEvent:
    """A listing worth telling the user about (M5 turns these into notifications)."""

    listing_id: int
    source: str
    source_id: str
    url: str
    title: str
    type: str
    price: int | None
    region: str | None = None
    old_price: int | None = None  # set for price drops
    also_on: list[str] = field(default_factory=list)  # newer duplicates on other sites
    possibly_same_as: list[str] = field(default_factory=list)  # older, only weakly linked


@dataclass
class SourceResult:
    name: str
    region: str | None = None  # None: region-agnostic source (one national crawl)
    status: str = "ok"  # ok / blocked / failed / stopped
    found: int = 0
    new: int = 0
    updated: int = 0
    price_changed: int = 0
    removed: int = 0
    links_gone: int = 0  # listings the link check found gone (counted on the job of their region)
    error: str | None = None
    complete: bool = False  # every start URL was crawled to its end (removals were judged)


@dataclass
class RunResult:
    run_id: int
    status: str  # ok / partial / failed / stopped
    sources: list[SourceResult] = field(default_factory=list)
    new_in_polygon: list[ListingEvent] = field(default_factory=list)
    price_drops: list[ListingEvent] = field(default_factory=list)  # in polygon, price went down


# ---- single-flight + background start (shared by the API and the scheduler) ---------------

_run_lock = threading.Lock()
# "Stop scrape": set by the API, polled by the worker thread between jobs, pages and listings.
# Cooperative on purpose: the thread is never killed, so browsers and the solve window close
# through the normal finally blocks.
_stop = threading.Event()
STOPPED_MESSAGE = "Stopped by user"


class RunStopped(Exception):
    """Raised inside a job when the user asked to stop; the job is then incomplete."""


class Progress:
    """Live progress of the running scrape, for GET /api/runs/latest. Kept in memory (the worker
    thread writes it, API threads read it) so a page load costs no database write. The finished
    per-job results live in run_sources; this only adds what the table cannot show cheaply:
    the job running now and how far along it is."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state: dict[str, Any] | None = None

    def begin(self, run_id: int, total: int, extra_total: int = 0) -> None:
        with self._lock:
            self._state = {
                "run_id": run_id,
                "total": total,
                "done": 0,  # jobs finished with any status (ok/partial/failed/blocked/stopped)
                # Work that is only known once the planned jobs run: the re-scrape of a source
                # parked for a CAPTCHA and each link check. Counted apart from total/done (the
                # "N of M sources" text stays true) but part of the bar, so it is never full
                # while this work is still ahead.
                "extra_total": extra_total,  # link checks are planned here, up front
                "extra_done": 0,
                "current": None,
                "waiting_captcha": [],  # sources whose solve window is open right now
                "finishing": False,  # jobs are over; closing browsers, notifying
            }

    def end(self) -> None:
        with self._lock:
            self._state = None

    def finishing(self) -> None:
        """All jobs are over but the run still closes browsers and sends its summary. Reported
        as its own phase so the UI does not fall back to "starting…" until the lock is freed."""
        with self._lock:
            if self._state is not None:
                self._state.update(
                    done=self._state["total"],
                    extra_done=self._state["extra_total"],
                    current=None,
                    finishing=True,
                )

    def extra_planned(self, count: int = 1) -> None:
        with self._lock:
            if self._state is not None:
                self._state["extra_total"] += count

    def extra_done(self, count: int = 1) -> None:
        with self._lock:
            if self._state is not None and count > 0:
                self._state["extra_done"] += count

    def job_started(self, source: str, region: str | None, phase: str = "scraping") -> None:
        with self._lock:
            if self._state is not None:
                self._state["current"] = {
                    "source": source,
                    "region": region,
                    # "rescrape" = again after a solved CAPTCHA; or "checking_links" (see
                    # link_check_started)
                    "phase": phase,
                    "page": 0,  # list pages loaded so far (of max_pages, a cap, not a forecast)
                    "max_pages": 0,
                    "listings": 0,
                }

    def link_check_started(self, source: str, total: int) -> None:
        """The link check of a source begins: `total` listing pages will be opened."""
        with self._lock:
            if self._state is not None:
                self._state["current"] = {
                    "source": source,
                    "region": None,  # one check covers every region of the source
                    "phase": "checking_links",
                    "links_checked": 0,
                    "links_total": total,
                }

    def link_checked(self, checked: int) -> None:
        with self._lock:
            if self._state is not None and self._state["current"] is not None:
                self._state["current"]["links_checked"] = checked

    def page(self, page: int, max_pages: int) -> None:
        with self._lock:
            if self._state is not None and self._state["current"] is not None:
                self._state["current"].update(page=page, max_pages=max_pages)

    def listings(self, count: int) -> None:
        with self._lock:
            if self._state is not None and self._state["current"] is not None:
                self._state["current"]["listings"] = count

    def job_done(self) -> None:
        with self._lock:
            if self._state is not None:
                self._state["done"] += 1
                self._state["current"] = None

    def clear_current(self) -> None:
        with self._lock:
            if self._state is not None:
                self._state["current"] = None

    def captcha_waiting(self, source: str, waiting: bool) -> None:
        with self._lock:
            if self._state is None:
                return
            names = self._state["waiting_captcha"]
            if waiting and source not in names:
                names.append(source)
            elif not waiting and source in names:
                names.remove(source)

    def snapshot(self) -> dict[str, Any] | None:
        """A copy safe to hand out, or None when no run has begun its jobs."""
        with self._lock:
            if self._state is None:
                return None
            current = self._state["current"]
            return {
                **self._state,
                "current": dict(current) if current is not None else None,
                "waiting_captcha": list(self._state["waiting_captcha"]),
            }


progress = Progress()


def is_running() -> bool:
    return _run_lock.locked()


def request_stop() -> None:
    _stop.set()


def stop_requested() -> bool:
    return _stop.is_set()


def _check_stop() -> None:
    if _stop.is_set():
        raise RunStopped(STOPPED_MESSAGE)


def start_background(
    settings: Settings,
    trigger: str,
    regions: list[str] | None = None,
    sources: list[str] | None = None,
) -> bool:
    """Start a run in a new worker thread. False if one is already running (single flight).
    `regions` restricts the run to those regions (default: every active region), `sources` to
    the enabled sources with those names (default: all enabled ones)."""
    if not _run_lock.acquire(blocking=False):
        return False
    # Cleared here, not in the worker: a stop clicked just after the start must not be wiped
    # by the thread getting going a moment later.
    _stop.clear()

    def work() -> None:
        # Imported here: the sources package imports parsers, which tests of this module
        # do not need.
        from app.scraping.sources import enabled_sources

        try:
            chosen = [s for s in enabled_sources(settings) if sources is None or s.name in sources]
            run_scrape(settings, chosen, trigger, regions=regions)
        except Exception:
            logger.exception("scrape run crashed")
        finally:
            _run_lock.release()

    threading.Thread(target=work, name="scrape-run", daemon=True).start()
    return True


def _release_browser(fetcher: Any, site: str) -> None:
    """Close the site's browser after its last job (frees ~300-700 MB). Never fails the run."""
    if fetcher is None:
        return
    try:
        fetcher.close_site(site)
    except Exception:  # noqa: BLE001 - the browser is closed again at the end of the run
        logger.warning("event=close_site_failed site=%r", site, exc_info=True)


def plan_jobs(sources: list[Source], regions: list[str]) -> list[tuple[Source, str | None]]:
    """The (source, region) jobs a run does: sources outermost so one site's pages stay together
    and the per-site rate limit is shared. A region-agnostic source is ONE job with region None,
    however many regions are asked for. Pure, so the API can tell an empty plan beforehand."""
    jobs: list[tuple[Source, str | None]] = []
    for source in sources:
        if getattr(source, "region_agnostic", False):
            if any(r in source.regions for r in regions):
                jobs.append((source, None))
        else:
            jobs.extend((source, r) for r in regions if r in source.regions)
    return jobs


# ---- helpers -------------------------------------------------------------------------------


def _short_error(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"[:ERROR_MAX_CHARS]


def _on_domain(url: str, domain: str) -> bool:
    """Only follow https links on the source's own domain (listing URLs come from scraped HTML)."""
    return is_https_on_domain(url, domain)


def download_thumbnail(
    client: httpx.Client, url: str, thumbnails_dir: Path, source: str, source_id: str
) -> str | None:
    """Download an image once to <thumbnails_dir>/<source>/<source_id>.<ext>.

    Returns the path relative to thumbnails_dir, or None. No resizing (no image library is
    approved): the caller passes the site's own thumbnail-sized URL, and we cap the size.
    """
    if not _SAFE_ID.match(source_id) or not _SAFE_ID.match(source):
        return None
    if urlsplit(url).scheme != "https":
        return None
    deadline = time.monotonic() + THUMBNAIL_DEADLINE_S
    try:
        with client.stream("GET", url) as response:
            content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
            ext = THUMBNAIL_EXTENSIONS.get(content_type)
            if response.status_code != 200 or ext is None:
                return None
            declared = response.headers.get("content-length", "")
            if declared.isdigit() and int(declared) > THUMBNAIL_MAX_BYTES:
                return None
            data = bytearray()
            for chunk in response.iter_bytes():
                data.extend(chunk)
                if len(data) > THUMBNAIL_MAX_BYTES or time.monotonic() > deadline:
                    return None
    except httpx.HTTPError as exc:
        logger.info("thumbnail download failed source=%s id=%s error=%s", source, source_id, exc)
        return None
    target = thumbnails_dir / source / f"{source_id}.{ext}"
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".part")
    tmp.write_bytes(bytes(data))
    tmp.replace(target)  # atomic, so a crash never leaves a truncated image behind
    return f"{source}/{source_id}.{ext}"


@dataclass
class _Context:
    """What one source run needs; bundled so helpers take one argument."""

    settings: Settings
    conn: Any
    fetcher: Any
    geocoder: Any
    http: httpx.Client
    result: RunResult
    active: set[str] = field(default_factory=set)  # regions whose events may notify
    region: str | None = None  # region of the (source, region) job being scraped
    details_used: int = 0  # detail pages fetched so far for the current source
    # Per source: ids of active listings a COMPLETE crawl did not see, the link check's first
    # candidates. Filled by _scrape_source, used after the source's last job.
    missing: dict[str, list[int]] = field(default_factory=dict)
    row_ids: list[int] = field(default_factory=list)  # run_sources row per result.sources entry
    check_stopped: bool = False  # the user stopped the run during a link check
    # Listings found in this run's searches. The search says they are alive, so a "gone" verdict
    # on one is only a strike (two on different days remove it), never an immediate removal.
    seen_ids: set[int] = field(default_factory=set)
    _rings: dict[str, Ring | None] = field(default_factory=dict)

    def ring_for(self, region: str | None) -> Ring | None:
        """The region's current search polygon (created from its seed on first use), cached for
        the run."""
        if region is None:
            return None
        if region not in self._rings:
            repo.ensure_seed_area(self.conn, region)
            area = repo.get_default_area(self.conn, region)
            self._rings[region] = (
                validate_polygon(json.loads(area["geojson"])) if area is not None else None
            )
        return self._rings[region]


def _group_and_filter_events(conn: Any, result: RunResult) -> None:
    """Cross-site dedupe after the sources ran, then trim the "new listing" events. A new
    listing that has a STRONG link (see core.dedupe.link_strength) to an older member of its
    group is the same property already known from another site: suppressed (listings found in
    this very run on two sites produce one message, the older one's). With only a WEAK link to
    older members it might be a different property, so it is announced "possibly the same as
    <sites>". "also on <sites>" lists newer members. Price drops are untouched: a drop on any
    member is news."""
    changed = repo.recompute_groups(conn)
    # Members that just joined a group with a hand-placed position take it over.
    repo.spread_manual_locations(conn)
    kept = []
    for event in result.new_in_polygon:
        group_id = repo.get_group_id(conn, event.listing_id)
        members = repo.group_members(conn, group_id) if group_id is not None else []
        me = next((m for m in members if m["id"] == event.listing_id), None)
        older = [m for m in members if m["id"] < event.listing_id]
        if me is not None and any(link_strength(me, m) == "strong" for m in older):
            logger.info(
                "event=notify_suppressed listing_id=%d group_id=%d", event.listing_id, group_id
            )
            continue  # an older member is certainly the same property: not new
        event.possibly_same_as = sorted({m["source"] for m in older})
        event.also_on = sorted({m["source"] for m in members if m["id"] > event.listing_id})
        kept.append(event)
    logger.info(
        "event=dedupe changed=%d new_suppressed=%d", changed, len(result.new_in_polygon) - len(kept)
    )
    result.new_in_polygon = kept


def _suppress_ignored_drops(conn: Any, result: RunResult) -> None:
    """Drop price-drop events of listings whose price alerts are muted (the listing or any active
    member of its group; groups are fresh at this point). New-listing alerts are unaffected."""
    kept = []
    for event in result.price_drops:
        if repo.is_price_alerts_ignored(conn, event.listing_id):
            logger.info(
                "event=notify_suppressed reason=price_alerts_ignored listing_id=%d",
                event.listing_id,
            )
            continue
        kept.append(event)
    result.price_drops = kept


def _detail_due(existing: Any) -> bool:
    """True if the detail page was never fetched, or not within DETAIL_REFETCH_AFTER."""
    fetched = existing["detail_fetched_at"] if existing is not None else None
    if not fetched:
        return True
    try:
        when = datetime.strptime(fetched, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError:
        return True
    return datetime.now(UTC) - when >= DETAIL_REFETCH_AFTER


def _region_to_keep(existing: Any, region: str | None) -> str | None:
    """Two region searches can both list a place near their border. A row whose exact coordinates
    lie inside its current region's box keeps that region instead of flipping to whichever
    search saw it last. Returns the region to keep, or None to take the new one."""
    if existing is None or region is None:
        return None
    current = existing["region"]
    if current is None or current == region or current not in REGIONS:
        return None
    if existing["geo_precision"] != "exact" or existing["lat"] is None or existing["lon"] is None:
        return None
    lat_min, lat_max, lon_min, lon_max = geocode_box(current)
    inside = lat_min <= existing["lat"] <= lat_max and lon_min <= existing["lon"] <= lon_max
    return current if inside else None


def _process_listing(ctx: _Context, source: Source, raw: RawListing, res: SourceResult) -> None:
    existing = repo.get_listing(ctx.conn, raw.source, raw.source_id)
    detail_fetched_at = existing["detail_fetched_at"] if existing is not None else None
    if existing is not None:
        # Seed what this page omits (price hidden, address only known from the detail page)
        # from the stored row, so geocoding and the saved values keep what was learned.
        for key in _KEEP_IF_MISSING:
            attr = "price_eur" if key == "price" else key
            if getattr(raw, attr) is None and existing[key] is not None:
                setattr(raw, attr, existing[key])

    # Region: the search that found the listing; for the region-agnostic crawl, the places its
    # address names. Set before the detail page/geocoder run: both use it (town name, geo box).
    raw.region = ctx.region or region_of_text(raw.address, raw.title)

    # A position the owner placed by hand is final: no detail page, no geocoding, no overwrite.
    manual = existing is not None and existing["location_manual_at"] is not None
    if manual:
        pass
    elif raw.lat is None and existing is not None and existing["geo_precision"] == "exact":
        raw.lat, raw.lon = existing["lat"], existing["lon"]  # coordinates never change; reuse
    elif (
        raw.lat is None
        and hasattr(source, "parse_detail")
        and _detail_due(existing)
        and ctx.details_used < ctx.settings.scrape_max_details
    ):
        raw = _with_detail(ctx, source, raw)
        detail_fetched_at = repo.now()  # also after a plain failure: retry in a week, not daily

    if ctx.region is None:  # the detail page may have brought a better address
        raw.region = region_of_text(raw.address, raw.title)
    kept = _region_to_keep(existing, raw.region)
    if kept is not None:
        logger.info(
            "event=region_kept source=%s id=%s kept=%s seen_in=%s",
            raw.source,
            raw.source_id,
            kept,
            raw.region,
        )
        raw.region = kept
    region = raw.region

    geo = None if manual else ctx.geocoder.resolve(raw)
    if geo is not None:
        lat, lon, precision = geo
    elif existing is not None:
        lat, lon, precision = existing["lat"], existing["lon"], existing["geo_precision"]
    else:
        lat = lon = precision = None
    if region is None and lat is not None and lon is not None:
        region = nearest_region(lat, lon)  # last resort: closest region centre within 25 km
    ring = ctx.ring_for(region)
    in_polygon = None
    if lat is not None and lon is not None and ring is not None:
        in_polygon = int(point_in_polygon(lon, lat, ring))

    thumbnail = existing["thumbnail_path"] if existing is not None else None
    if thumbnail is not None and not (ctx.settings.thumbnails_dir / thumbnail).is_file():
        thumbnail = None  # file vanished (volume wiped): fetch again
    image_hosts = getattr(source, "image_hosts", (source.domain,))
    if (
        thumbnail is None
        and raw.thumbnail_url
        and any(_on_domain(raw.thumbnail_url, host) for host in image_hosts)
    ):
        thumbnail = download_thumbnail(
            ctx.http, raw.thumbnail_url, ctx.settings.thumbnails_dir, raw.source, raw.source_id
        )

    values: dict[str, Any] = {
        "source": raw.source,
        "source_id": raw.source_id,
        "url": raw.url,
        "title": raw.title,
        "type": raw.type,
        "price": raw.price_eur,
        "area_m2": raw.area_m2,
        "plot_ares": raw.plot_ares,
        "rooms": raw.rooms,
        "address": raw.address,
        "lat": lat,
        "lon": lon,
        "geo_precision": precision,
        "thumbnail_path": thumbnail,
        "in_polygon": in_polygon,
        "detail_fetched_at": detail_fetched_at,
        "region": region,
    }
    event = ListingEvent(
        0, raw.source, raw.source_id, raw.url, raw.title, raw.type, raw.price_eur, region=region
    )
    notify = in_polygon == 1 and region in ctx.active  # listings of inactive regions stay quiet

    if existing is None:
        event.listing_id = repo.insert_listing(ctx.conn, values)
        ctx.seen_ids.add(event.listing_id)
        res.new += 1
        if notify:
            ctx.result.new_in_polygon.append(event)
        return

    event.listing_id = existing["id"]
    ctx.seen_ids.add(existing["id"])
    old_price = existing["price"]
    price_differs = values["price"] is not None and values["price"] != old_price
    repo.update_listing(
        ctx.conn, existing["id"], values, values["price"] if price_differs else None, manual
    )
    if any(values[k] != existing[k] for k in _TRACKED):
        res.updated += 1
    if price_differs and old_price is not None:
        res.price_changed += 1
        # A row the link check removed on two strikes is silent until an alive check restores it.
        if values["price"] < old_price and notify and not repo.is_strike_removed(existing):
            event.old_price = old_price
            ctx.result.price_drops.append(event)


def _with_detail(ctx: _Context, source: Source, raw: RawListing) -> RawListing:
    """Fetch the detail page for coordinates. A block aborts the source; any other problem
    only costs this listing its exact position (it falls back to geocoding)."""
    ctx.details_used += 1
    if not _on_domain(raw.url, source.domain):
        # %r: the URL is scraped (untrusted) and could carry CR/LF to forge log lines.
        logger.warning("detail skipped, url not on %s: %r", source.domain, raw.url)
        return raw
    try:
        page = ctx.fetcher.fetch(source.name, raw.url)
        return source.parse_detail(page.html, raw)  # type: ignore[attr-defined]
    except (SiteBlocked, RunStopped):
        raise
    except Exception as exc:  # noqa: BLE001 - one bad detail page must not sink the source
        logger.warning("detail failed source=%s id=%s error=%s", raw.source, raw.source_id, exc)
        return raw


def _scrape_source(ctx: _Context, source: Source, res: SourceResult) -> None:
    seen: set[str] = set()
    complete = True  # False when we stopped early; then "not seen" proves nothing
    ctx.details_used = 0
    try:
        complete, all_explicit_empty = _crawl(ctx, source, res, seen)
    except RunStopped:
        res.found = len(seen)  # what was reached before the stop; no removals are judged
        raise
    res.found = len(seen)
    if not seen and not all_explicit_empty:
        # A Palanga search normally has results; none at all smells like a soft block
        # (empty shell page, changed markup). Do not count anything as removed.
        raise SiteBlocked("no listings found on any results page")
    # All start URLs explicitly said "no results" (e.g. rinka in a region without ads): the job
    # is fine, finds 0, and as a complete crawl it registers misses as usual.
    res.complete = complete
    if complete:
        # Scoped to this job's region (None = the whole national crawl): listings of a region
        # that was not searched, e.g. an inactive one, are never judged by this run.
        # Before the miss counters move: these are the link check's candidates.
        ctx.missing.setdefault(source.name, []).extend(
            repo.active_unseen(ctx.conn, source.name, seen, ctx.region)
        )
        res.removed = repo.register_misses(ctx.conn, source.name, seen, MISS_LIMIT, ctx.region)


def _parse_failure(ctx: _Context, source: Source, url: str, page: Any, exc: Exception) -> Exception:
    """Save the page the parser choked on (the fetcher may not support it: tests) and return the
    exception to raise instead: a ValueError whose message ends in the snapshot path, which
    must stay visible under ERROR_MAX_CHARS, so the original message is what gets shortened."""
    snapshot = ""
    save = getattr(ctx.fetcher, "save_parse_failure", None)
    if save is not None:
        try:
            snapshot = save(
                source.name, url, page.html, _short_error(exc), ctx.region, final_url=page.url
            )
        except Exception:  # noqa: BLE001 - best effort, never mask the parse error
            logger.warning("event=debug_snapshot_failed site=%s", source.name, exc_info=True)
    # %r on scraped values: a URL could carry CR/LF to forge log lines.
    logger.error(
        "event=parse_failed site=%s url=%r error=%r snapshot=%s",
        source.name, url, str(exc)[:500], snapshot or "none",
    )  # fmt: skip
    if not snapshot:
        return exc
    note = f" — snapshot {snapshot}"
    text = str(exc) if isinstance(exc, ValueError) else f"{type(exc).__name__}: {exc}"
    room = ERROR_MAX_CHARS - len("ValueError: ") - len(note)
    return ValueError(f"{text[: max(room, 0)]}{note}")


def _crawl(ctx: _Context, source: Source, res: SourceResult, seen: set[str]) -> tuple[bool, bool]:
    """Fetch and store every results page of the job. Returns (complete, all_explicit_empty):
    complete is False if it ended early (page cap); all_explicit_empty is True when every start
    URL ended on the site's own "no results" page (NoResults), so finding nothing is genuine.
    Raises RunStopped when the user asked to stop, checked before every page load and listing
    (a listing may load its detail page)."""
    complete = True
    start_urls = source.search_urls(LISTING_TYPES, ctx.region)
    explicit_empty = 0
    for start_url in start_urls:
        url: str | None = start_url
        pages = 0
        while url:
            if pages >= ctx.settings.max_pages_for(ctx.region):
                logger.warning("page cap reached source=%s url=%s", source.name, start_url)
                complete = False
                break
            if not _on_domain(url, source.domain):
                raise ValueError(f"refusing to fetch off-domain url {url[:200]}")
            _check_stop()
            progress.page(pages, ctx.settings.max_pages_for(ctx.region))  # pages done so far
            page = ctx.fetcher.fetch(source.name, url)
            pages += 1
            progress.page(pages, ctx.settings.max_pages_for(ctx.region))
            try:
                listings, next_url, raw_count = source.parse_list(page.html, page.url)
            except NoResults:
                logger.info("event=no_results site=%s url=%r", source.name, url)
                explicit_empty += 1
                break
            except (SiteBlocked, RunStopped):
                raise
            except Exception as exc:  # noqa: BLE001 - re-raised with the snapshot named
                raise _parse_failure(ctx, source, url, page, exc) from exc
            if raw_count == 0 and next_url:
                # The site says more pages follow, yet this one shows no cards at all: a soft
                # block or changed markup. Stopping quietly would pass a truncated crawl off
                # as complete. (Cards the parser dropped, e.g. all sold, do not count here.)
                raise SiteBlocked("empty results page although a next page exists")
            if not listings and raw_count > 0:
                url = next_url  # every card was filtered out (sold/rented): keep paging
                continue
            fresh = [item for item in listings if item.source_id not in seen]
            if not fresh:  # the site repeated itself (or no results): the genuine end
                break
            for raw in fresh:
                _check_stop()
                seen.add(raw.source_id)
                _process_listing(ctx, source, raw, res)
                progress.listings(len(seen))
            url = next_url
    return complete, bool(start_urls) and explicit_empty == len(start_urls)


# ---- link check ----------------------------------------------------------------------------


def _link_targets(ctx: _Context, source: Source) -> list[Any]:
    """Listings to open for `source`, or [] when it must not be checked now: it was blocked or
    stopped in this run (a blocked site proves nothing), or no job of it finished ok. First the
    listings a complete crawl did not see, then the weekly rotation of the longest-unchecked, from
    the regions this run really scraped."""
    jobs = [r for r in ctx.result.sources if r.name == source.name]
    if any(r.status in ("blocked", "stopped") for r in jobs):
        return []
    ok = [r for r in jobs if r.status == "ok"]
    if not ok:
        return []
    regions = None if any(r.region is None for r in ok) else {str(r.region) for r in ok}
    missing = [i for i in ctx.missing.get(source.name, []) if i not in ctx.seen_ids][
        : max(0, ctx.settings.scrape_link_checks_missing)
    ]
    settings = ctx.settings
    limit = settings.scrape_link_checks
    if source.name in settings.scrape_headed_sources:  # bot-protected: fewer page loads
        limit = min(limit, settings.scrape_link_checks_protected)
    rotation = repo.link_check_rotation(
        ctx.conn,
        source.name,
        regions,
        set(missing),
        max(0, limit),
        restores_only=source.name in settings.scrape_link_no_rotation_sources,
    )
    return repo.get_link_targets(ctx.conn, missing) + rotation


def _load_verdict(ctx: _Context, source: Source, target: Any) -> tuple[str | None, bool]:
    """One page load: (why the listing is gone, or None; whether the page positively shows it
    alive). (None, False) is "no verdict". Raises SiteBlocked, and any other failure (timeout,
    HTTP 500) as it is: the caller gives no verdict for it."""
    url = target["url"]
    try:
        page = ctx.fetcher.fetch(source.name, url)
        reason = linkcheck.judge(source, url, target["source_id"], page)
        alive = reason is None and linkcheck.is_alive(source, url, target["source_id"], page)
        return reason, alive
    except SiteBlocked:
        raise
    except FetchError as exc:
        reason = linkcheck.gone_from_status(exc.status) if exc.status else None
        if reason is None:
            raise
        return reason, False


def _record_gone(ctx: _Context, source: Source, target: Any, reason: str) -> None:
    repo.mark_link_gone(ctx.conn, target["id"], reason)
    # The listing may have been found new / cheaper in this very run: nothing to announce now.
    ctx.result.new_in_polygon = [
        e for e in ctx.result.new_in_polygon if e.listing_id != target["id"]
    ]
    ctx.result.price_drops = [e for e in ctx.result.price_drops if e.listing_id != target["id"]]
    # Counted on the job of the listing's region (region-agnostic sources have just one job).
    jobs = [i for i, r in enumerate(ctx.result.sources) if r.name == source.name]
    index = next((i for i in jobs if ctx.result.sources[i].region == target["region"]), jobs[0])
    ctx.result.sources[index].links_gone += 1


def _strike(ctx: _Context, source: Source, target: Any, reason: str) -> None:
    """A listing the search showed in this very run was judged gone. Only a hard signal (HTTP
    404/410, an ended marker) counts, and only as a strike: the second one, from a later day,
    removes it. A redirect proves too little for a listing the site still lists."""
    if reason == linkcheck.REDIRECT_REASON:
        logger.info(
            "event=link_check_no_verdict site=%s id=%r reason=redirect",
            source.name, target["source_id"],
        )  # fmt: skip
        return
    strikes = repo.add_link_strike(ctx.conn, target["id"])
    logger.info(
        "event=link_strike site=%s id=%r strikes=%d", source.name, target["source_id"], strikes
    )
    if strikes >= repo.LINK_STRIKES_TO_REMOVE:
        _record_gone(ctx, source, target, reason)


def _check_links(ctx: _Context, source: Source) -> None:
    """The link check of one source (see app.scraping.linkcheck for the verdict rules): open each
    target through the normal fetcher, so rate limit and block detection apply. A block ends the
    check for the site (verdicts given before it stand); a failed load gives no verdict; the Stop
    button ends it after the page being loaded."""
    targets = _link_targets(ctx, source)
    if not targets:
        return
    progress.link_check_started(source.name, len(targets))
    try:
        for done, target in enumerate(targets):
            _check_stop()
            progress.link_checked(done)
            if not _on_domain(target["url"], source.domain):
                logger.warning(
                    "link check skipped, url not on %s: %r", source.domain, target["url"]
                )
                continue
            try:
                reason, alive = _load_verdict(ctx, source, target)
            except SiteBlocked as exc:
                logger.warning(
                    "event=link_check_blocked site=%s reason=%r", source.name, exc.reason
                )
                return
            except RunStopped:  # a stop is not a failed page: end the whole check
                raise
            except Exception as exc:  # noqa: BLE001 - one bad page gives no verdict
                logger.warning(
                    "event=link_check site=%s id=%r verdict=none reason=%r",
                    source.name, target["source_id"], _short_error(exc),
                )  # fmt: skip
                continue
            logger.info(
                "event=link_check site=%s id=%r verdict=%s reason=%r",
                source.name, target["source_id"],
                "gone" if reason else "alive" if alive else "none", reason or "",
            )  # fmt: skip
            if reason and target["removed_at"]:
                repo.mark_link_checked(ctx.conn, target["id"])  # already removed: nothing to add
            elif reason and target["id"] in ctx.seen_ids:
                _strike(ctx, source, target, reason)
            elif reason:
                _record_gone(ctx, source, target, reason)
            elif alive:
                repo.mark_link_alive(ctx.conn, target["id"])
            else:
                repo.mark_link_checked(ctx.conn, target["id"])  # no verdict: strikes stay
    except RunStopped:
        ctx.check_stopped = True
        logger.info("link check stopped source=%s", source.name)
    finally:
        progress.clear_current()
        for index, res in enumerate(ctx.result.sources):
            if res.name == source.name and res.links_gone and index < len(ctx.row_ids):
                repo.set_links_gone(ctx.conn, ctx.row_ids[index], res.links_gone)


def _attempt_source(ctx: _Context, source: Source, res: SourceResult) -> str | None:
    """Scrape one source into `res`, turning exceptions into a status. Returns the URL that
    blocked us (for the CAPTCHA flow) when the source ended up blocked."""
    blocked_url = None
    try:
        _scrape_source(ctx, source, res)
    except RunStopped:
        res.status, res.error = "stopped", STOPPED_MESSAGE
        logger.info("source stopped source=%s", source.name)
    except SiteBlocked as exc:
        res.status, res.error = "blocked", exc.reason[:ERROR_MAX_CHARS]
        blocked_url = exc.url or source.search_urls(LISTING_TYPES, ctx.region)[0]
        logger.warning("source blocked source=%s reason=%s", source.name, exc.reason)
    except Exception as exc:  # noqa: BLE001 - isolate failures between sources
        res.status, res.error = "failed", _short_error(exc)
        logger.exception("source failed source=%s", source.name)
    return blocked_url


def _record_source(ctx: _Context, run_source_id: int, res: SourceResult) -> None:
    repo.finish_run_source(
        ctx.conn,
        run_source_id,
        status=res.status,
        found=res.found,
        new_count=res.new,
        updated=res.updated,
        price_changed=res.price_changed,
        removed=res.removed,
        error=res.error,
        links_gone=res.links_gone,
    )
    logger.info(
        "source done source=%s status=%s found=%d new=%d updated=%d price_changed=%d removed=%d",
        res.name, res.status, res.found, res.new, res.updated, res.price_changed, res.removed,
    )  # fmt: skip


@dataclass
class _Parked:
    """A source that got blocked in this run, with every (region) job of it that is waiting."""

    source: Source
    blocked_url: str
    reason: str
    jobs: list[tuple[str | None, int, int]] = field(default_factory=list)  # region, row id, index
    unsolved: str = ""  # why the solve ended without a retry (set by _solve_blocked_source)
    rescrapes_counted: int = 0  # re-scrapes already reported to the progress bar


def _solve_blocked_source(
    ctx: _Context, parked: _Parked, notifier: Notifier
) -> list[tuple[int, SourceResult]] | None:
    """Let a human solve the challenge of a blocked source in a headed browser (same profile),
    then scrape the source's waiting regions again. Returns [(job index, new result)] (a
    still-blocked result ends the list), or None if it stays blocked (cancelled, timed out,
    challenge still showing). Runs after all other sources, so one waiting human never delays
    the rest of the run."""
    source, blocked_url, reason = parked.source, parked.blocked_url, parked.reason
    settings = ctx.settings
    with virtual_display(settings.in_container, settings.vnc_port) as display:
        solve = None
        try:
            ctx.fetcher.begin_solve(source.name, blocked_url, display.name if display else None)
            solve = captcha.registry.begin(
                source.name,
                blocked_url,
                settings.captcha_timeout_min * 60,
                vnc_password=display.vnc_password if display else "",
            )
            notifier.captcha_needed(source.name, reason, link_token=solve.link_token)
            progress.captcha_waiting(source.name, True)
            try:
                outcome = captcha.registry.wait(solve, should_stop=stop_requested)
            finally:
                progress.captcha_waiting(source.name, False)
            logger.info("event=solve_finished site=%r outcome=%s", source.name, outcome)
            if outcome != "done":
                parked.unsolved = outcome  # "timeout" or "cancelled"
                return None
            still = ctx.fetcher.solve_check(source.name)
            if still:
                logger.warning("event=solve_still_blocked site=%r reason=%s", source.name, still)
                parked.unsolved = "challenge still showing"
                return None
            outcomes: list[tuple[int, SourceResult]] = []
            for position, (region, row_id, _index) in enumerate(parked.jobs):
                ctx.region = region
                repo.start_run_source(ctx.conn, row_id)  # shown as scraping again
                res = SourceResult(name=source.name, region=region)
                progress.job_started(source.name, region, phase="rescrape")
                try:
                    _attempt_source(ctx, source, res)  # in the headed context, cookies now valid
                finally:
                    progress.clear_current()
                    progress.extra_done()
                    parked.rescrapes_counted += 1
                if res.status == "blocked":
                    parked.unsolved = "blocked again after the solve"
                    if position == 0:
                        return None  # the solve did not help: everything stays blocked
                    break
                outcomes.append((position, res))
                if res.status == "stopped":
                    break
            return outcomes
        finally:
            # Runs even when begin_solve itself failed halfway (window open, no solve yet).
            if solve is not None:
                captcha.registry.finish(solve)
            # Later runs reopen the profile the normal way (headed or not).
            ctx.fetcher.end_solve(source.name)


def _explain_unsolved(
    ctx: _Context, entry: _Parked, solved_positions: set[int], text: str, *, replace: bool = False
) -> None:
    """Keep the still-blocked jobs of a parked source blocked, but say in their error why no
    solve is pending any more (the status panel shows this instead of a dead CAPTCHA link).
    `text` is appended to the block reason, or replaces the error when `replace` is set."""
    for position, (_region, run_source_id, index) in enumerate(entry.jobs):
        res = ctx.result.sources[index]
        if position in solved_positions or res.status != "blocked":
            continue
        base = (res.error or entry.reason)[:ERROR_MAX_CHARS]
        if replace:
            res.error = text[:ERROR_MAX_CHARS]
        else:
            note = f" (CAPTCHA not solved: {text})"
            res.error = base[: ERROR_MAX_CHARS - len(note)] + note
        _record_source(ctx, run_source_id, res)


def _mark_stopped(ctx: _Context, entry: _Parked, solved_positions: set[int]) -> None:
    """After a stop, the still-blocked jobs of a parked source were not retried: record them as
    stopped (not blocked), so the UI offers no CAPTCHA link for a solve window that is gone."""
    for position, (_region, run_source_id, index) in enumerate(entry.jobs):
        if position in solved_positions:
            continue
        res = ctx.result.sources[index]
        if res.status != "blocked":
            continue
        res.status = "stopped"
        res.error = f"{STOPPED_MESSAGE} (was blocked: {entry.reason})"[:ERROR_MAX_CHARS]
        _record_source(ctx, run_source_id, res)


def _handle_parked(
    ctx: _Context, entry: _Parked, notifier: Notifier, result: RunResult, settings: Settings
) -> None:
    """After all jobs: let a human solve a blocked source and re-scrape it (or explain why not)."""
    if stop_requested():
        _mark_stopped(ctx, entry, solved_positions=set())
        return
    if not settings.captcha_solve_enabled:
        notifier.captcha_needed(entry.source.name, entry.reason, solve_enabled=False)
        return
    try:
        solved = _solve_blocked_source(ctx, entry, notifier)
    except Exception as exc:  # noqa: BLE001 - e.g. no display tools: stays blocked
        logger.exception("event=solve_failed site=%r", entry.source.name)
        # The whole text is stored under ERROR_MAX_CHARS, so the exception gets what the
        # short prefix leaves (the CDP attach error carries its debug-file path early).
        prefix = f"{entry.reason[:60]} — the CAPTCHA window could not open ({type(exc).__name__}: "
        text = prefix + f"{exc}"[: ERROR_MAX_CHARS - len(prefix) - 1] + ")"
        _explain_unsolved(ctx, entry, set(), text, replace=True)
        try:
            notifier.failure(f"{entry.source.name} CAPTCHA window", text)
        except Exception:  # noqa: BLE001 - the alert is best effort
            logger.exception("event=solve_failed_notify site=%r", entry.source.name)
        return
    for position, new_res in solved or []:
        _region, run_source_id, index = entry.jobs[position]
        result.sources[index] = new_res
        _record_source(ctx, run_source_id, new_res)
    solved_positions = {p for p, _ in solved or []}
    if stop_requested():  # released a waiting solve, or stopped the re-scrape midway
        _mark_stopped(ctx, entry, solved_positions=solved_positions)
    elif entry.unsolved:
        _explain_unsolved(
            ctx, entry, solved_positions, entry.unsolved.replace("timeout", "timed out")
        )


def run_scrape(settings: Settings, sources: list[Source], trigger: str, **kwargs: Any) -> RunResult:
    """Run the scrape (see _run_scrape). The progress is cleared however it ends, and only after
    the final notification, so the API shows no idle gap while the run still holds the lock."""
    try:
        return _run_scrape(settings, sources, trigger, **kwargs)
    finally:
        progress.end()


def _run_scrape(
    settings: Settings,
    sources: list[Source],
    trigger: str,
    *,
    fetcher: Any = None,
    geocoder: Any = None,
    http_client: httpx.Client | None = None,
    notifier: Notifier | None = None,
    regions: list[str] | None = None,
) -> RunResult:
    """Run every source once per active region (or per region in `regions`). A region-agnostic
    source (one national crawl) runs once, whatever the number of regions. `fetcher` /
    `geocoder` / `http_client` are injectable for tests; by default they are the real browser,
    Nominatim geocoder and an httpx client."""
    settings.ensure_dirs()
    notifier = notifier or Notifier(settings.discord_webhook_url, settings.public_base_url)
    domains = {s.name: s.domain for s in sources}
    conn = connect(settings.db_path)
    result = RunResult(run_id=0, status="failed")  # run_id 0 = create_run never succeeded
    own_http = http_client is None
    http = http_client
    own_fetcher = fetcher is None
    try:
        migrate(conn)
        http = http or httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=20)
        if fetcher is None:
            if settings.test_fake_block:
                from app.scraping.testhook import FakeBlockFetcher

                fetcher = FakeBlockFetcher(settings.browser_dir, settings.test_fake_block)
            else:
                fetcher = BrowserFetcher(  # starts Chromium lazily
                    settings.browser_dir,
                    headed_sites=frozenset(settings.scrape_headed_sources),
                    unautomated_sites=frozenset(settings.scrape_unautomated_sources),
                    in_container=settings.in_container,
                )
        geocoder = geocoder or Geocoder(conn, client=http)  # shares (and never closes) `http`
        run_id = repo.create_run(conn, trigger)
        result.run_id = run_id
        db_active = repo.active_regions(conn)
        # `regions` only limits which jobs run; alerts follow what the user watches (the DB's
        # active regions), so a one-region manual run still reports a listing of another one.
        active = regions if regions is not None else db_active
        ctx = _Context(settings, conn, fetcher, geocoder, http, result, active=set(db_active))
        logger.info("event=run_plan regions=%s", ",".join(active))
        jobs = plan_jobs(sources, active)
        # Blocked sources are parked and handled last (see _solve_blocked_source). Once a source
        # is blocked, its remaining regions are not requested again in this run.
        parked: dict[str, _Parked] = {}
        # One Chromium at a time: a site's browser is closed right after its LAST planned job.
        last_job = {source.name: i for i, (source, _region) in enumerate(jobs)}
        # Every job gets its row now, 'pending', so the UI can list what is still to come.
        rows: list[int] = []
        for source, region in jobs:
            result.sources.append(SourceResult(name=source.name, region=region))
            rows.append(repo.create_run_source(conn, run_id, source.name, region, "pending"))
        ctx.row_ids = rows
        # Each source's link check is one planned step from the start (a step added later would
        # shrink the bar), settled in the loop below whether or not the check really runs.
        link_checks_on = settings.scrape_link_checks > 0 or settings.scrape_link_checks_missing > 0
        progress.begin(run_id, len(jobs), len(last_job) if link_checks_on else 0)
        for index, (source, region) in enumerate(jobs):
            try:
                res, run_source_id = result.sources[index], rows[index]
                if stop_requested():
                    res.status, res.error = "stopped", STOPPED_MESSAGE + " (not started)"
                    _record_source(ctx, run_source_id, res)
                    progress.job_done()
                    continue
                if source.name in parked:
                    res.status, res.error = "blocked", "skipped: source blocked earlier in this run"
                    _record_source(ctx, run_source_id, res)
                    parked[source.name].jobs.append((region, run_source_id, index))
                    progress.extra_planned()  # its re-scrape, if the CAPTCHA gets solved
                    progress.job_done()
                    continue
                ctx.region = region
                repo.start_run_source(conn, run_source_id)
                progress.job_started(source.name, region)
                blocked_url = _attempt_source(ctx, source, res)
                _record_source(ctx, run_source_id, res)
                progress.job_done()
                if blocked_url is not None:
                    parked[source.name] = _Parked(
                        source,
                        blocked_url,
                        res.error or "blocked",
                        [(region, run_source_id, index)],
                    )
                    progress.extra_planned()
            finally:
                if last_job[source.name] == index:
                    try:
                        _check_links(ctx, source)
                    except Exception:  # noqa: BLE001 - the check is a bonus, never fails the run
                        logger.exception("event=link_check_failed site=%s", source.name)
                    if link_checks_on:
                        progress.extra_done()  # once per source: this is its last job
                    _release_browser(fetcher, source.name)
        for entry in parked.values():
            try:
                _handle_parked(ctx, entry, notifier, result, settings)
            finally:
                # Jobs of this source that were not re-scraped (unsolved, stopped) are over too.
                progress.extra_done(len(entry.jobs) - entry.rescrapes_counted)
        try:
            _group_and_filter_events(conn, result)
        except Exception:  # noqa: BLE001 - a dedupe problem must not lose the run's results
            logger.exception("event=dedupe_failed")
        try:
            _suppress_ignored_drops(conn, result)
        except Exception:  # noqa: BLE001 - on failure the alerts go out rather than get lost
            logger.exception("event=ignore_filter_failed")
        statuses = {s.status for s in result.sources}
        if "stopped" in statuses or ctx.check_stopped:
            result.status = "stopped"  # only when a job (or a link check) was cut short
        elif statuses <= {"ok"}:
            result.status = "ok"
        elif "ok" in statuses:
            result.status = "partial"
    except Exception as exc:
        # The run died before it could report per source. Tell the user, then let the caller log.
        notifier.failure("whole run", _short_error(exc))
        raise
    finally:
        progress.finishing()  # ended by run_scrape once the summary has been sent
        # Each step is independent: a failing close must not skip finish_run or conn.close().
        try:
            if own_fetcher and fetcher is not None:
                fetcher.close()
        finally:
            try:
                if own_http and http is not None:
                    http.close()
            finally:
                try:
                    if result.run_id:
                        # Normally nothing is left open; after a crash this keeps the unfinished
                        # jobs from showing as waiting/running forever.
                        repo.close_open_run_sources(conn, result.run_id, "run aborted")
                        repo.finish_run(conn, result.run_id, result.status)
                finally:
                    conn.close()
    notifier.run_finished(result, domains)
    logger.info(
        "run done id=%d status=%s new_in_polygon=%d price_drops=%d",
        result.run_id, result.status, len(result.new_in_polygon), len(result.price_drops),
    )  # fmt: skip
    return result
