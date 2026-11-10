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
