import pytest

from app.core.urls import is_https_on_domain


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        ("https://domoplius.lt/skelbimai/1", True),
        ("https://www.domoplius.lt/x", True),
        ("https://DOMOPLIUS.LT/x", True),
        ("https://domoplius.lt./x", True),
        ("https://domoplius.lt:443/x", True),
        # The review's bypass: urlsplit says domoplius.lt, browsers say evil.com.
        ("https://evil.com\@domoplius.lt/x", False),
        ("https://evil.com\.domoplius.lt/x", False),
        ("https://domoplius.lt@evil.com/x", False),
        ("https://user:pw@domoplius.lt/x", False),
        ("https://domoplius.lt.evil.com/x", False),
        ("https://evil-domoplius.lt/x", False),
        ("http://domoplius.lt/x", False),
        ("javascript:alert(1)//domoplius.lt", False),
        ("https://domoplius.lt\t.evil.com/", False),
        ("https://domo plius.lt/", False),
        ("https://domoplius.lt:99999/x", False),
        ("https://domoplius.lt:abc/x", False),
        ("", False),
        (None, False),
    ],
)
def test_is_https_on_domain(url: str | None, ok: bool) -> None:
    assert is_https_on_domain(url, "domoplius.lt") is ok
