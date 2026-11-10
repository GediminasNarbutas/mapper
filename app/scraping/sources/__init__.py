"""Registry of implemented sources. To add one: import its SOURCE and add it to ALL_SOURCES
(see docs/adding-a-source.md)."""

import logging

from app.scraping.base import Source
from app.scraping.sources import domoplius
from app.settings import Settings

logger = logging.getLogger(__name__)

ALL_SOURCES: dict[str, Source] = {
    domoplius.SOURCE.name: domoplius.SOURCE,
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
