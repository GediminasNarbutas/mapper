"""Registry of implemented sources. To add one: import its SOURCE and add it to ALL_SOURCES
(see docs/adding-a-source.md)."""

import logging

from app.scraping.base import Source
from app.scraping.sources import (
    aruodas,
    capital,
    domoplius,
    kampas,
    kurortont,
    ntpulsas,
    pajuriobustai,
    rinka,
    skelbiu,
)
from app.settings import Settings

logger = logging.getLogger(__name__)

ALL_SOURCES: dict[str, Source] = {
    domoplius.SOURCE.name: domoplius.SOURCE,
    pajuriobustai.SOURCE.name: pajuriobustai.SOURCE,
    kurortont.SOURCE.name: kurortont.SOURCE,
    capital.SOURCE.name: capital.SOURCE,
    kampas.SOURCE.name: kampas.SOURCE,
    ntpulsas.SOURCE.name: ntpulsas.SOURCE,
    rinka.SOURCE.name: rinka.SOURCE,
    skelbiu.SOURCE.name: skelbiu.SOURCE,
    aruodas.SOURCE.name: aruodas.SOURCE,
}


def enabled_sources(settings: Settings) -> list[Source]:
    """Sources switched on via SOURCES=a,b (empty list = all implemented)."""
    if settings.test_fake_block:  # test hook, env only: a run with just the fake blocked source
        from app.scraping.testhook import FakeBlockSource

        return [FakeBlockSource()]
    if not settings.sources:
        return list(ALL_SOURCES.values())
    unknown = [n for n in settings.sources if n not in ALL_SOURCES]
    if unknown:
        logger.warning("unknown sources ignored: %s", ",".join(unknown))
    return [ALL_SOURCES[n] for n in settings.sources if n in ALL_SOURCES]
