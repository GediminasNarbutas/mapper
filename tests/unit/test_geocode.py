from collections.abc import Iterator

import httpx
import pytest

from app.db.connection import connect, migrate
from app.scraping import geocode
from app.scraping.base import RawListing
from app.scraping.geocode import USER_AGENT, Geocoder, Throttle, lookup, settlement_centroid


@pytest.fixture
def conn(tmp_path) -> Iterator:
    c = connect(tmp_path / "t.db")
    migrate(c)
    yield c
    c.close()


def listing(**kw) -> RawListing:
    base = {
        "source": "s",
        "source_id": "1",
        "url": "https://s.lt/1",
        "title": "Butas Palangoje",
        "type": "apartment",
    }
    return RawListing(**{**base, **kw})


class Nominatim:
    """httpx MockTransport handler that records requests and answers from a script."""

    def __init__(self, answers: list) -> None:
        self.answers = list(answers)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(200, json=answer)


def geocoder(conn, handler, times=None) -> Geocoder:
    ticks = iter(times) if times else None
    client = httpx.Client(
        transport=httpx.MockTransport(handler), headers={"User-Agent": USER_AGENT}
    )
    sleeps: list[float] = []
    g = Geocoder(
        conn,
        client,
        clock=(lambda: next(ticks)) if ticks else (lambda: 0.0),
        sleep=sleeps.append,
    )
    g.sleeps = sleeps  # type: ignore[attr-defined]
    return g


def hit(lat: float = 55.97, lon: float = 21.08) -> list:
    return [{"lat": str(lat), "lon": str(lon)}]


def test_embedded_coordinates_win_without_any_request(conn) -> None:
    handler = Nominatim([])
    result = geocoder(conn, handler).resolve(listing(lat=55.9, lon=21.0, address="Some g."))
    assert result == (55.9, 21.0, "exact")
    assert handler.requests == []


def test_nominatim_used_when_no_coordinates(conn) -> None:
    handler = Nominatim([hit()])
    result = geocoder(conn, handler).resolve(listing(address="Vaivorykštės g., Palanga"))
    assert result == (55.97, 21.08, "geocoded")
    request = handler.requests[0]
    assert request.url.params["format"] == "jsonv2"
    assert request.url.params["countrycodes"] == "lt"
    assert request.url.params["limit"] == "1"
    assert request.url.params["q"] == "Vaivorykštės g., Palanga"
    assert request.headers["user-agent"] == "mapper-local/1.0"


def test_hit_is_cached_across_geocoder_instances(conn) -> None:
    first = Nominatim([hit()])
    geocoder(conn, first).resolve(listing(address="X g., Palanga"))
    second = Nominatim([])  # would fail with IndexError if called
    result = geocoder(conn, second).resolve(listing(address="x g., palanga"))  # case-insensitive
    assert result == (55.97, 21.08, "geocoded")
    assert second.requests == []


def test_miss_is_cached_and_falls_back_to_centroid(conn) -> None:
    handler = Nominatim([[]])
    g = geocoder(conn, handler)
    first = g.resolve(listing(address="Nera g., Šventoji, Palanga"))
    second = g.resolve(listing(address="Nera g., Šventoji, Palanga"))
    assert first is not None and first[2] == "approx"
    assert second == first
    assert len(handler.requests) == 1  # the miss was remembered
    row = conn.execute("SELECT lat, lon FROM geocode_cache").fetchone()
    assert row["lat"] is None


def test_http_error_is_not_cached(conn) -> None:
    handler = Nominatim([httpx.ConnectError("down"), hit()])
    g = geocoder(conn, handler)
    first = g.resolve(listing(address="A g., Palanga"))
    assert first is not None and first[2] == "approx"
    assert conn.execute("SELECT COUNT(*) FROM geocode_cache").fetchone()[0] == 0
    assert g.resolve(listing(address="A g., Palanga")) == (55.97, 21.08, "geocoded")


def test_hit_far_from_palanga_is_treated_as_miss(conn) -> None:
    handler = Nominatim([hit(54.69, 25.28)])  # a namesake street in Vilnius
    result = geocoder(conn, handler).resolve(
        listing(address="Vytauto g., Palanga", region="palanga")
    )
    assert result is not None and result[2] == "approx"


def test_hit_in_another_region_is_a_miss_but_fine_for_that_region(conn) -> None:
    kaunas_hit = hit(54.90, 23.90)
    wrong = geocoder(conn, Nominatim([kaunas_hit])).resolve(
        listing(address="Vytauto g., Palanga", region="palanga")
    )
    assert wrong is not None and wrong[2] == "approx"
    right = geocoder(conn, Nominatim([kaunas_hit])).resolve(
        listing(address="Vytauto g., Kaunas", region="kaunas")
    )
    assert right == (54.90, 23.90, "geocoded")


def test_named_city_without_a_geocode_hit_sits_at_the_city_centre(conn) -> None:
    result = geocoder(conn, Nominatim([[]])).resolve(
        listing(title="Butas", address="Kaunas", region="kaunas")
    )
    assert result is not None and result[2] == "approx" and abs(result[0] - 54.8985) < 0.01


def test_requests_are_spaced_at_least_one_second(conn) -> None:
    handler = Nominatim([hit(), hit()])
    # clock readings: stamp #1, check #2 (0.2s later), stamp #2
    g = geocoder(conn, handler, times=[10.0, 10.2, 11.0])
    g.resolve(listing(address="A g., Palanga"))
    g.resolve(listing(address="B g., Palanga"))
    assert g.sleeps == [pytest.approx(0.8)]  # type: ignore[attr-defined]


def test_nothing_known_returns_none(conn) -> None:
    handler = Nominatim([[]])
    result = geocoder(conn, handler).resolve(listing(title="Butas", address="Raseiniai"))
    assert result is None


def test_no_address_skips_nominatim(conn) -> None:
    handler = Nominatim([])
    result = geocoder(conn, handler).resolve(listing(address=None))
    assert result is not None and result[2] == "approx"  # title says Palangoje
    assert handler.requests == []


@pytest.mark.parametrize(
    ("text", "expected_lat_range"),
    [
        ("Šventojoje", (56.0, 56.05)),
        ("SVENTOJI", (56.0, 56.05)),
        ("Kunigiškėse, Palangoje", (55.95, 55.99)),  # village beats municipality
        ("Monciškėse", (55.95, 55.98)),
        ("Palangoje", (55.9, 55.93)),
        ("Nemirsetoje", (55.99, 56.0)),
        ("Būtingėje", (56.05, 56.08)),
    ],
)
def test_settlement_centroids_match_declined_names(text, expected_lat_range) -> None:
    point = settlement_centroid(text)
    assert point is not None
    assert expected_lat_range[0] <= point[0] <= expected_lat_range[1]


def test_unknown_settlement_has_no_centroid() -> None:
    assert settlement_centroid("Raseiniai", None) is None


@pytest.mark.parametrize("body", [[{"lat": "55.97"}], {"error": "x"}, [{"lat": None, "lon": 1}]])
def test_malformed_json_shape_is_not_cached_and_falls_back(conn, body) -> None:
    g = geocoder(conn, Nominatim([body]))
    result = g.resolve(listing(address="A g., Palanga"))
    assert result is not None and result[2] == "approx"
    assert conn.execute("SELECT COUNT(*) FROM geocode_cache").fetchone()[0] == 0


def test_non_json_body_is_not_cached(conn) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"<html>oops</html>")

    g = geocoder(conn, handler)
    result = g.resolve(listing(address="A g., Palanga"))
    assert result is not None and result[2] == "approx"
    assert conn.execute("SELECT COUNT(*) FROM geocode_cache").fetchone()[0] == 0


def test_429_stops_nominatim_for_the_rest_of_the_run(conn) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(429)

    g = geocoder(conn, handler)
    first = g.resolve(listing(address="A g., Palanga"))
    second = g.resolve(listing(address="B g., Palanga"))
    assert first is not None and first[2] == "approx"
    assert second is not None and second[2] == "approx"
    assert len(requests) == 1
    assert conn.execute("SELECT COUNT(*) FROM geocode_cache").fetchone()[0] == 0


def test_the_one_second_clock_is_shared_by_every_geocoder_in_the_process(conn, monkeypatch) -> None:
    # A run's Geocoder and an API lookup are different instances but one Nominatim client as far
    # as the usage policy is concerned: together they must stay under 1 request per second.
    sleeps: list[float] = []
    ticks = iter([10.0, 10.2, 11.0])
    monkeypatch.setattr(geocode, "PROCESS_THROTTLE", Throttle(lambda: next(ticks), sleeps.append))
    first = Geocoder(conn, httpx.Client(transport=httpx.MockTransport(Nominatim([hit()]))))
    second = Geocoder(conn, httpx.Client(transport=httpx.MockTransport(Nominatim([hit()]))))
    first.resolve(listing(address="A g., Palanga"))
    second.resolve(listing(address="B g., Palanga"))
    assert sleeps == [pytest.approx(0.8)]


def api_client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler), headers={"User-Agent": USER_AGENT})


@pytest.fixture
def no_wait(monkeypatch) -> None:
    monkeypatch.setattr(geocode, "PROCESS_THROTTLE", Throttle(lambda: 0.0, lambda s: None))


def test_lookup_returns_the_point_and_caches_it(conn, no_wait) -> None:
    handler = Nominatim([hit(55.93, 21.07)])
    assert lookup(conn, "Vytauto g. 5, Palanga", "palanga", api_client(handler)) == (55.93, 21.07)
    assert lookup(conn, "vytauto g. 5, palanga", "palanga", api_client(Nominatim([]))) == (
        55.93,
        21.07,
    )
    assert handler.requests[0].headers["user-agent"] == "mapper-local/1.0"


def test_lookup_without_a_hit_or_outside_the_region_is_none(conn, no_wait) -> None:
    assert lookup(conn, "Nera g., Palanga", "palanga", api_client(Nominatim([[]]))) is None
    far = Nominatim([hit(54.69, 25.28)])  # a namesake street in Vilnius
    assert lookup(conn, "Vytauto g., Palanga", "palanga", api_client(far)) is None


def test_lookup_survives_a_network_failure(conn, no_wait) -> None:
    down = Nominatim([httpx.ConnectError("down")])
    assert lookup(conn, "A g., Palanga", "palanga", api_client(down)) is None
    assert conn.execute("SELECT COUNT(*) FROM geocode_cache").fetchone()[0] == 0


# ---- districts (Kauno r. / Vilniaus r.) --------------------------------------------------------

KAUNAS_CENTRE = (54.8985, 23.9036)
GARLIAVA = (54.82, 23.87)  # inside the district part of the Kaunas seed
JONAVA = (55.08, 24.28)  # inside the geocode box margin, outside the seed ring


def test_district_text_never_falls_back_to_the_city_centre() -> None:
    assert settlement_centroid("Dvaro g., Garliava, Kauno r.", None) is None
    assert settlement_centroid("Nemenčinė, Vilniaus r.", "Namas") is None
    assert settlement_centroid("Kaunas", None) == KAUNAS_CENTRE  # the city itself still works
    assert settlement_centroid("Klaipėdos r.", None) is None  # as before
    # A known settlement named beside the district still wins.
    assert settlement_centroid("Šventoji, Kauno r.", None) == (56.0262, 21.0889)


def test_district_listing_without_a_geocode_hit_is_not_placed_in_the_city(conn) -> None:
    g = geocoder(conn, Nominatim([[]]))
    raw = listing(address="Dvaro g., Garliava, Kauno r.", title="Garliava", region="kaunas")
    assert g.resolve(raw) is None  # stored without a position, never shown as a city listing


def test_every_sources_district_address_form_stays_out_of_the_city(conn) -> None:
    forms = [
        "Dvaro g., Garliava, Kauno r.",  # aruodas, kampas, skelbiu, domoplius-style
        "Garliava, Kauno r.",  # rinka
        "Kauno r.",
    ]
    for address in forms:
        g = geocoder(conn, Nominatim([[]]))
        assert g.resolve(listing(address=address, title="Namas", region="kaunas")) is None, address


def test_district_hit_must_lie_inside_the_seed_not_just_the_box(conn) -> None:
    far = [{"lat": str(JONAVA[0]), "lon": str(JONAVA[1])}]
    g = geocoder(conn, Nominatim([far]))
    raw = listing(address="Dvaro g., Jonava, Kauno r.", title="Namas", region="kaunas")
    assert g.resolve(raw) is None  # in the box, outside the ring: a miss
    near = [{"lat": str(GARLIAVA[0]), "lon": str(GARLIAVA[1])}]
    g = geocoder(conn, Nominatim([near]))
    result = g.resolve(
        listing(address="Dvaro g., Garliava, Kauno r.", title="Namas", region="kaunas")
    )
    assert result == (*GARLIAVA, "geocoded")


def test_city_addresses_keep_the_box_rule_only(conn) -> None:
    far = [{"lat": str(JONAVA[0]), "lon": str(JONAVA[1])}]
    g = geocoder(conn, Nominatim([far]))
    result = g.resolve(listing(address="Dvaro g., Kaunas", region="kaunas"))
    assert result == (*JONAVA, "geocoded")


def test_district_in_the_title_does_not_veto_the_city_centre() -> None:
    """Only the ADDRESS is judged for "Kauno r.": a title mentioning it proves little."""
    assert settlement_centroid("Kaunas", "Namas Kauno r.") == KAUNAS_CENTRE
    assert settlement_centroid("Garliava, Kauno r.", "Butas") is None  # the address still vetoes
