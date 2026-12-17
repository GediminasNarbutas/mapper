"""Discord notifications through an incoming webhook.

Rules that matter here:
- A notification problem must never fail or stall a scrape run: every public method catches
  everything and only logs. The webhook URL is a secret (anyone holding it can post), so it is
  never logged and exception messages (which can contain the URL) are reduced to their type.
- Text from scraped pages ends up in messages. Discord does not render HTML, but it does render
  markdown and @mentions, so text is cleaned and `allowed_mentions` forbids every ping.
- With no webhook configured, each message is only logged (one line), no network.
"""

import logging
import re
import time
from collections.abc import Callable, Sequence
from typing import Any
from urllib.parse import quote

import httpx

from app.core.regions import REGIONS
from app.core.urls import is_https_on_domain

logger = logging.getLogger(__name__)

# Discord limits: title 256, description 4096, at most 10 embeds per message.
TITLE_MAX = 256
DESCRIPTION_MAX = 4000
ERROR_MAX = 300
EMBEDS_PER_MESSAGE = 10
# More new listings than this become one digest instead of one embed each.
DIGEST_THRESHOLD = 5
DIGEST_TOP = 10
MAX_RETRY_WAIT_S = 10.0
REQUEST_TIMEOUT_S = 10.0  # per network operation
SEND_DEADLINE_S = 15.0  # wall clock for one whole send, retry included

COLOR_NEW = 0x2ECC71
COLOR_DROP = 0xE67E22
COLOR_ALERT = 0xE74C3C

# Characters that would turn scraped text into markdown (links, bold, code, quotes...).
_MARKDOWN = re.compile(r"[\[\]()<>*_~`|\\]")
# In a URL these (and whitespace) could close our `<...>` wrapper or open a markdown link, so
# they are percent-encoded. Encoding keeps the link working: servers decode %XX the same way.
_URL_UNSAFE = re.compile(r"[<>\[\]()*_~`|\"'\s]")


def clean(text: str | None, limit: int) -> str:
    """Make scraped text safe and short: no markdown, no mentions, one line, truncated."""
    text = _MARKDOWN.sub("", text or "")
    text = " ".join(text.split())
    text = text.replace("@", "@​")  # zero-width space: "@everyone" no longer parses
    return text if len(text) <= limit else text[: limit - 1] + "…"


def safe_url(url: str) -> str:
    """A (domain-checked) scraped URL with every markdown-significant character percent-encoded."""
    return _URL_UNSAFE.sub(lambda m: f"%{ord(m.group()):02X}", url)


def region_tag(region: str | None) -> str:
    """'[Kaunas] ' for a known region key, else ''. Built from our own registry, never from
    scraped text, so it needs no cleaning."""
    return f"[{REGIONS[region].name}] " if region in REGIONS else ""


def format_price(price: int | None) -> str:
    return "price n/a" if price is None else f"{price:,} €".replace(",", " ")


def price_text(price: int | None, old_price: int | None) -> str:
    """'300 000 € → 297 000 € (−1%)' for a drop, else just the price."""
    if old_price is not None and price is not None and old_price > 0:
        pct = (old_price - price) / old_price * 100
        return f"{format_price(old_price)} → {format_price(price)} (−{pct:.0f}%)"
    return format_price(price)


class Notifier:
    def __init__(
        self,
        webhook_url: str,
        base_url: str,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._url = webhook_url.strip()
        self.base_url = base_url.rstrip("/")
        self._transport = transport
        self._sleep = sleep
        self._clock = clock

    # ---- delivery --------------------------------------------------------------------------

    def send(self, content: str, embeds: list[dict[str, Any]] | None = None) -> bool:
        """POST one message. Returns whether Discord accepted it; never raises."""
        summary = content or (embeds[0].get("title", "") if embeds else "")
        if not self._url:
            logger.info("event=notify_skipped reason=no_webhook message=%s", summary[:120])
            return False
        payload = {
            "content": content[:1900],
            "embeds": (embeds or [])[:EMBEDS_PER_MESSAGE],
            "allowed_mentions": {"parse": []},  # never ping anyone, whatever the text says
        }
        deadline = self._clock() + SEND_DEADLINE_S
        try:
            with httpx.Client(transport=self._transport) as client:
                response = client.post(self._url, json=payload, timeout=self._budget(deadline))
                if response.status_code == 429 or response.status_code >= 500:
                    wait = self._retry_wait(response)
                    if wait >= deadline - self._clock():  # no time left for wait + a second try
                        logger.warning("event=notify_failed reason=deadline")
                        return False
                    self._sleep(wait)
                    response = client.post(self._url, json=payload, timeout=self._budget(deadline))
            if response.status_code >= 300:
                logger.warning("event=notify_failed status=%d", response.status_code)
                return False
        except Exception as exc:  # noqa: BLE001 - notifications must never break the caller
            logger.warning("event=notify_failed error=%s", type(exc).__name__)
            return False
        logger.info("event=notify_sent message=%s", summary[:120])
        return True

    def _budget(self, deadline: float) -> float:
        """Per-operation timeout, shrunk so a single send can never outlast the deadline."""
        return max(0.1, min(REQUEST_TIMEOUT_S, deadline - self._clock()))

    @staticmethod
    def _retry_wait(response: httpx.Response) -> float:
        wait = 1.0
        if response.status_code == 429:
            try:
                wait = float(response.json().get("retry_after", wait))
            except (ValueError, TypeError, AttributeError):
                pass
        return min(max(wait, 0.0), MAX_RETRY_WAIT_S)

    # ---- message builders --------------------------------------------------------------------

    def _listing_embed(
        self, event: Any, domains: dict[str, str], *, color: int, old_price: int | None = None
    ) -> dict[str, Any]:
        description = (
            f"{price_text(event.price, old_price)} · {clean(event.type, 20)} · "
            f"{clean(event.source, 40)}"
        )
        also_on = getattr(event, "also_on", None)
        if also_on:  # same property on other sites (cross-site dedupe)
            description += " · also on " + ", ".join(clean(s, 40) for s in also_on)
        possibly = getattr(event, "possibly_same_as", None)
        if possibly:  # an older ad that might be this very property (weak match)
            description += " · possibly the same as " + ", ".join(clean(s, 40) for s in possibly)
        embed: dict[str, Any] = {
            "title": region_tag(getattr(event, "region", None))
            + (clean(event.title, TITLE_MAX - 30) or "Listing"),
            "description": description,
            "color": color,
        }
        # The URL comes from a scraped page: link it only if it is https on the source's domain.
        domain = domains.get(event.source)
        if domain and is_https_on_domain(event.url, domain):
            embed["url"] = safe_url(event.url)
        return embed

    def _digest(
        self, header: str, events: Sequence[Any], domains: dict[str, str], color: int
    ) -> tuple[str, list[dict[str, Any]]]:
        cheapest = sorted(events, key=lambda e: (e.price is None, e.price or 0))[:DIGEST_TOP]
        lines = []
        for e in cheapest:
            link = domains.get(e.source) and is_https_on_domain(e.url, domains[e.source])
            # <> stops Discord from unfurling a preview; safe_url keeps the URL from closing them
            suffix = f" <{safe_url(e.url)}>" if link else ""
            also = getattr(e, "also_on", None)
            also_text = " (also on " + ", ".join(clean(s, 40) for s in also) + ")" if also else ""
            possibly = getattr(e, "possibly_same_as", None)
            if possibly:
                also_text += " (possibly the same as " + ", ".join(clean(s, 40) for s in possibly)
                also_text += ")"
            lines.append(
                f"{region_tag(getattr(e, 'region', None))}"
                f"{price_text(e.price, getattr(e, 'old_price', None))} · "
                f"{clean(e.type, 20)} · {clean(e.title, 80)}"
                f"{also_text}{suffix}"
            )
        lines.append(f"\nOpen the map: {self.base_url}/")
        embed = {
            "title": f"{len(events)} {header}",
            "description": "\n".join(lines)[:DESCRIPTION_MAX],
            "color": color,
        }
        return "", [embed]

    def new_listings(self, events: Sequence[Any], domains: dict[str, str]) -> bool:
        if not events:
            return False
        if len(events) <= DIGEST_THRESHOLD:
            embeds = [self._listing_embed(e, domains, color=COLOR_NEW) for e in events]
            return self.send(f"New listings in your area: {len(events)}", embeds)
        content, embeds = self._digest("new listings in your area", events, domains, COLOR_NEW)
        return self.send(content, embeds)

    def price_drops(self, events: Sequence[Any], domains: dict[str, str]) -> bool:
        if not events:
            return False
        if len(events) <= DIGEST_THRESHOLD:
            embeds = [
                self._listing_embed(e, domains, color=COLOR_DROP, old_price=e.old_price)
                for e in events
            ]
            return self.send(f"Price drops: {len(events)}", embeds)
        content, embeds = self._digest("price drops", events, domains, COLOR_DROP)
        return self.send(content, embeds)

    def captcha_needed(
        self, site: str, reason: str, solve_enabled: bool = True, link_token: str = ""
    ) -> bool:
        site_text = clean(site, 40)
        if solve_enabled:
            link = f"{self.base_url}/captcha/{quote(site, safe='')}"
            if link_token:
                # Fragment, not query: it never reaches the server, so it cannot land in access
                # logs. The solve page reads it and sends it as a header.
                link += f"#t={link_token}"
            description = f"Solve it here: {link}"
        else:
            description = "Manual solving is switched off (CAPTCHA_SOLVE_ENABLED=false)."
        embed = {
            "title": f"{site_text} needs a human",
            "description": f"{description}\nReason: {clean(reason, ERROR_MAX)}",
            "color": COLOR_ALERT,
        }
        return self.send("", [embed])

    def failure(self, what: str, error: str, region: str | None = None) -> bool:
        """A source (or the whole run) failed."""
        embed = {
            "title": f"Scrape failure: {region_tag(region)}{clean(what, 60)}",
            "description": clean(error, ERROR_MAX),
            "color": COLOR_ALERT,
        }
        return self.send("", [embed])

    def run_finished(self, result: Any, domains: dict[str, str]) -> None:
        """End-of-run notifications: new listings, price drops, failed sources."""
        try:
            self.new_listings(result.new_in_polygon, domains)
            self.price_drops(result.price_drops, domains)
            for source in result.sources:
                if source.status == "failed":
                    self.failure(
                        source.name,
                        source.error or "unknown error",
                        getattr(source, "region", None),
                    )
        except Exception:  # noqa: BLE001 - belt and braces; send() already never raises
            logger.warning("event=notify_failed", exc_info=True)
