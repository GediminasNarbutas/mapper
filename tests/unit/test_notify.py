"""Discord notifier: payload shape, batching, safety of scraped text, retries, never raising."""

import json
from dataclasses import dataclass, field

import httpx

from app.core.notify import DIGEST_THRESHOLD, Notifier, clean

URL = "https://discord.example/api/webhooks/123/SECRET-TOKEN"
DOMAINS = {"fake": "fake.lt"}


@dataclass
class Event:
    title: str = "Butas"
    price: int | None = 100_000
    old_price: int | None = None
    url: str = "https://fake.lt/1"
    source: str = "fake"
    type: str = "apartment"
    also_on: list = field(default_factory=list)
    possibly_same_as: list = field(default_factory=list)


@dataclass
class FakeResult:
    new_in_polygon: list = field(default_factory=list)
    price_drops: list = field(default_factory=list)
    sources: list = field(default_factory=list)


def notifier(handler, url: str = URL, sleeps: list | None = None) -> Notifier:
    return Notifier(
        url,
        "http://192.168.1.10:8080/",
        transport=httpx.MockTransport(handler),
        sleep=(sleeps if sleeps is not None else []).append,
    )


class Recorder:
    def __init__(self, *statuses: int) -> None:
        self.bodies: list[dict] = []
        self.statuses = list(statuses) or [204]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.bodies.append(json.loads(request.content))
        status = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
        return httpx.Response(status, json={"retry_after": 0.5} if status == 429 else {})


def test_few_new_listings_are_one_embed_each() -> None:
    rec = Recorder()
    events = [Event(title=f"Flat {i}", url=f"https://fake.lt/{i}") for i in range(DIGEST_THRESHOLD)]
    assert notifier(rec).new_listings(events, DOMAINS)
    (body,) = rec.bodies
    assert len(body["embeds"]) == DIGEST_THRESHOLD
    assert body["embeds"][0]["url"] == "https://fake.lt/0"
    assert "100 000" in body["embeds"][0]["description"]


def test_many_new_listings_become_one_digest_of_the_cheapest_ten() -> None:
    rec = Recorder()
    events = [
        Event(title=f"Flat {i}", price=1000 * (20 - i), url=f"https://fake.lt/{i}")
        for i in range(15)
    ]
    notifier(rec).new_listings(events, DOMAINS)
    (body,) = rec.bodies
    (embed,) = body["embeds"]
    assert embed["title"].startswith("15 ")
    lines = embed["description"].splitlines()
    assert sum("Flat" in line for line in lines) == 10
    assert "Flat 14" in lines[0]  # cheapest (6 000 EUR) first
    assert "Flat 4" not in embed["description"]  # beyond the top ten
    assert "http://192.168.1.10:8080/" in embed["description"]


def test_price_drop_shows_old_new_and_percent() -> None:
    rec = Recorder()
    notifier(rec).price_drops([Event(price=90_000, old_price=100_000)], DOMAINS)
    description = rec.bodies[0]["embeds"][0]["description"]
    assert "100 000 €" in description and "90 000 €" in description and "10%" in description


def test_price_drop_digest_also_shows_old_new_and_percent() -> None:
    rec = Recorder()
    events = [
        Event(price=90_000 + i, old_price=100_000 + i, url=f"https://fake.lt/{i}")
        for i in range(DIGEST_THRESHOLD + 1)
    ]
    notifier(rec).price_drops(events, DOMAINS)
    lines = rec.bodies[0]["embeds"][0]["description"].splitlines()
    assert "100 000 € → 90 000 € (−10%)" in lines[0]


def test_mentions_are_disabled_and_text_defanged() -> None:
    rec = Recorder()
    nasty = Event(title="@everyone [click](https://evil.example) **bold** @here")
    notifier(rec).new_listings([nasty], DOMAINS)
    body = rec.bodies[0]
    assert body["allowed_mentions"] == {"parse": []}
    title = body["embeds"][0]["title"]
    assert "@everyone" not in title and "@here" not in title
    assert "](" not in title and "**" not in title


def test_listing_links_only_on_the_source_domain() -> None:
    rec = Recorder()
    events = [
        Event(url="https://evil.example/x"),
        Event(url="https://evil.com" + chr(92) + "@fake.lt/"),
        Event(url="javascript:alert(1)"),
        Event(url="https://fake.lt/ok"),
    ]
    notifier(rec).new_listings(events, DOMAINS)
    urls = [e.get("url") for e in rec.bodies[0]["embeds"]]
    assert urls == [None, None, None, "https://fake.lt/ok"]


def test_long_fields_are_truncated() -> None:
    assert len(clean("x" * 5000, 256)) == 256
    rec = Recorder()
    notifier(rec).failure("src", "e" * 5000)
    assert len(rec.bodies[0]["embeds"][0]["description"]) <= 300


def test_captcha_message_has_solve_link_and_no_secret() -> None:
    rec = Recorder()
    notifier(rec).captcha_needed("domoplius", "challenge marker 'cf-turnstile'")
    text = json.dumps(rec.bodies[0])
    assert "http://192.168.1.10:8080/captcha/domoplius" in text
    assert "SECRET-TOKEN" not in text


def test_captcha_link_carries_the_token_in_the_fragment() -> None:
    rec = Recorder()
    notifier(rec).captcha_needed("domoplius", "blocked", link_token="tok_abc-123")
    description = rec.bodies[0]["embeds"][0]["description"]
    assert "http://192.168.1.10:8080/captcha/domoplius#t=tok_abc-123" in description
    assert "?t=" not in description and "SECRET-TOKEN" not in json.dumps(rec.bodies[0])


def test_captcha_message_without_solving_has_no_link_or_token() -> None:
    rec = Recorder()
    notifier(rec).captcha_needed("domoplius", "x", solve_enabled=False, link_token="tok")
    assert "tok" not in json.dumps(rec.bodies[0]) and "/captcha/" not in json.dumps(rec.bodies[0])


def test_retries_once_on_429_honoring_retry_after() -> None:
    rec, sleeps = Recorder(429, 204), []
    assert notifier(rec, sleeps=sleeps).failure("a", "b")
    assert len(rec.bodies) == 2 and sleeps == [0.5]


def test_retries_once_on_5xx_then_gives_up() -> None:
    rec = Recorder(503)
    assert not notifier(rec).failure("a", "b")
    assert len(rec.bodies) == 2


def test_client_error_is_not_retried() -> None:
    rec = Recorder(400)
    assert not notifier(rec).failure("a", "b")
    assert len(rec.bodies) == 1


def test_no_webhook_means_no_network(caplog) -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise AssertionError("network used")

    with caplog.at_level("INFO"):
        assert not notifier(boom, url="").failure("a", "b")
    assert "notify_skipped" in caplog.text


def test_network_failure_never_raises_nor_leaks_the_url(caplog) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url}")

    with caplog.at_level("INFO"):
        assert not notifier(down).failure("a", "b")
    assert "SECRET-TOKEN" not in caplog.text


def test_run_finished_sends_new_drops_and_failures() -> None:
    rec = Recorder()
    from app.scraping.runner import SourceResult

    result = FakeResult(
        new_in_polygon=[Event()],
        price_drops=[Event(price=90_000, old_price=100_000)],
        sources=[SourceResult("ok-src"), SourceResult("bad", status="failed", error="boom")],
    )
    notifier(rec).run_finished(result, DOMAINS)
    titles = [b["content"] or b["embeds"][0]["title"] for b in rec.bodies]
    assert len(titles) == 3
    assert "Scrape failure: bad" in titles[2]


# ---- URL sanitizing (markdown injection) and the total send deadline --------------------------

EVIL = "https://fake.lt/x>[Log-in](https://evil.example)"  # no space: passes the domain check
BAD_CHARS = "<>[]()*_~`|\"'"


def test_embed_url_cannot_smuggle_markdown() -> None:
    rec = Recorder()
    notifier(rec).new_listings([Event(url=EVIL)], DOMAINS)
    url = rec.bodies[0]["embeds"][0]["url"]
    assert not any(ch in url for ch in BAD_CHARS + " ")
    assert url.startswith("https://fake.lt/x")


def test_digest_link_cannot_close_the_angle_brackets_or_start_a_link() -> None:
    rec = Recorder()
    events = [Event(url=EVIL, price=1000 + i) for i in range(DIGEST_THRESHOLD + 1)]
    notifier(rec).new_listings(events, DOMAINS)
    description = rec.bodies[0]["embeds"][0]["description"]
    assert "](" not in description and ">[" not in description
    for line in description.splitlines():
        if "fake.lt" in line:
            inside = line.split("<", 1)[1].rsplit(">", 1)[0]  # what sits between the wrapper <>
            assert not any(ch in inside for ch in BAD_CHARS + " ")


def test_ordinary_urls_survive_sanitizing() -> None:
    rec = Recorder()
    notifier(rec).new_listings([Event(url="https://fake.lt/butai/1-a?x=1&y=2#top")], DOMAINS)
    assert rec.bodies[0]["embeds"][0]["url"] == "https://fake.lt/butai/1-a?x=1&y=2#top"


class SlowClock:
    """A clock the transport handler pushes forward, standing in for slow network I/O."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_total_deadline_stops_the_retry() -> None:
    clock, calls = SlowClock(), []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        clock.now += 16  # the first attempt alone used the whole budget
        return httpx.Response(503)

    n = Notifier(
        URL, "http://x", transport=httpx.MockTransport(handler), clock=clock, sleep=lambda s: None
    )
    assert not n.failure("a", "b")
    assert len(calls) == 1


def test_retry_wait_is_not_allowed_to_overrun_the_deadline() -> None:
    clock, calls = SlowClock(), []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        clock.now += 8
        return httpx.Response(429, json={"retry_after": 10})

    n = Notifier(
        URL, "http://x", transport=httpx.MockTransport(handler), clock=clock, sleep=lambda s: None
    )
    assert not n.failure("a", "b")
    assert len(calls) == 1  # 8 s used + 10 s wait would pass the 15 s budget


def test_new_listing_also_on_other_sites_says_so() -> None:
    rec = Recorder()
    notifier(rec).new_listings([Event(also_on=["kampas", "rinka"])], DOMAINS)
    assert rec.bodies[0]["embeds"][0]["description"].endswith("also on kampas, rinka")
    rec = Recorder()
    events = [
        Event(also_on=["kampas"], url=f"https://fake.lt/{i}") for i in range(DIGEST_THRESHOLD + 1)
    ]
    notifier(rec).new_listings(events, DOMAINS)
    assert "(also on kampas)" in rec.bodies[0]["embeds"][0]["description"]


def test_new_listing_possibly_same_as_older_site_says_so() -> None:
    rec = Recorder()
    notifier(rec).new_listings([Event(possibly_same_as=["kampas", "rinka"])], DOMAINS)
    assert rec.bodies[0]["embeds"][0]["description"].endswith("possibly the same as kampas, rinka")
    rec = Recorder()
    events = [
        Event(possibly_same_as=["kampas"], url=f"https://fake.lt/{i}")
        for i in range(DIGEST_THRESHOLD + 1)
    ]
    notifier(rec).new_listings(events, DOMAINS)
    assert "(possibly the same as kampas)" in rec.bodies[0]["embeds"][0]["description"]
