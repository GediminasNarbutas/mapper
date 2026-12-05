"""The fixture leak checker: it must pass on the committed fixtures and catch the risky patterns."""

from scripts import check_fixtures
from scripts.check_fixtures import scan_text


def rules(text: str) -> list[str]:
    return [rule for _, rule in scan_text(text)]


def test_committed_fixtures_have_no_personal_data(capsys):
    assert check_fixtures.main([]) == 0, capsys.readouterr().out


def test_placeholders_pass():
    clean = (
        '<a href="mailto:redacted@example.com">x</a> +37000000000 '
        "&quot;seller&quot;:&quot;Redacted Agent&quot; "
        '<a href="https://x.lt/author/redacted/" title="Peržiūrėti visus įrašus, kuriuos parašė '
        'Redacted Agent">'
        '<span class="author-name" itemprop="name">Redacted Agent</span>'
        '<input name="es_auth_nonce_1" value="redacted"> logo@2x.png'
    )
    assert rules(clean) == []


def test_catches_each_risky_pattern():
    assert rules("write to jonas@gmail.com") == ["email"]
    assert rules("call +370 612 34567") == ["phone"]
    assert rules("&quot;seller&quot;:&quot;Jonas Jonaitis, UAB X&quot;") == ["field:seller"]
    assert rules('{"agent":"Jonas Jonaitis"}') == ["field:agent"]
    assert rules('"broker": "Jonas"') == ["field:broker"]
    assert rules('<a href="/author/jonas123/">') == ["wordpress author slug"]
    assert rules('<span class="author-name" itemprop="name">\n Jonas\t</span>') == ["author-name"]
    assert rules('title="Peržiūrėti visus įrašus, kuriuos parašė Jonas"') == ["author link title"]
    person = '<span itemtype="https://schema.org/Person" itemscope><b itemprop="name">Jonas</b>'
    assert rules(person) == ["person itemprop=name"]
    assert rules('x truncate min-w-0">Jonas Jonaitis</div></section></a>') == ["seller line"]
    assert rules('{"nonce":"bc3a7828a9"}') == ["nonce/csrf token"]
    assert rules('<input name="es_auth_nonce_1" value="5911e418cf">') == ["nonce/csrf token"]
    assert rules('<meta name="csrf-token" content="abc">') == ["nonce/csrf token"]
    assert rules("key=AIzaSyA1234567890abcdefghijklmnop") == ["google api key"]


def test_reports_line_numbers_without_the_secret(tmp_path, capsys):
    (tmp_path / "page.html").write_text("ok\nmail jonas@gmail.com\n", encoding="utf-8")
    assert check_fixtures.main([str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert "page.html:2: email" in out
    assert "jonas" not in out


def test_catches_broker_names_in_free_text():
    assert rules("KREIPTIS Į NEKILNOJAMOJO TURTO BROKERĮ JONĄ JONAITĮ Tel.") == [
        "broker name in text"
    ]
    assert rules('content="NT brokere Jonas Jonaitis Palanga, brokere palanga"') == [
        "broker name in text"
    ]
    assert rules("BROKERĮ REDACTED AGENT Tel.: +37000000000 brokere Redacted Agent Palanga") == []


def test_catches_phones_in_any_country_and_local_forms():
    for text in (
        "WhatsApp:: +1 514 6126237",
        "call +44 (20) 7946 0958 now",
        "+49-30-1234567",
        "+370 612 34567",
        "tel: 8 612 34567",
        "mob. 8 612 34567",
        "mob. (8-612) 34567",
        "mob. 861234567",
        '<a href="tel:+37061234567">x</a>',
        '<a href="https://wa.me/37061234567">x</a>',
        "whatsapp: 0037061234567",
    ):
        assert "phone" in rules(text), text


def test_phone_placeholder_and_lookalikes_pass():
    for text in (
        '<a href="tel:+37000000000">+370 000 00000</a>',
        "price 235,000 EUR (2,775 / m2) area 84.68",
        "lat 55.9715 lng 21.0871 id 5079723",
        "img/1234567890abcdef.jpg?v=550 p359133 id-5079723",
        "https://x.lt/storage/24500518/conversions/1-big.jpg",
        "tel: 112",
        "+3 rooms",
    ):
        assert rules(text) == [], text
