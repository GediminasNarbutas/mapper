"""Scan saved test fixtures for personal data that must not be committed.

Usage: uv run python scripts/check_fixtures.py [dir ...]   (default: tests/sources/fixtures)
Exits 1 and prints file:line plus the rule name (never the matched text, so the output itself
leaks nothing) when a fixture holds a real email/phone, a person's name in a seller/agent/
broker/author field, an unredacted WordPress nonce or a Google API key.
Placeholders that pass: redacted@example.com, +37000000000, "Redacted Agent", "Redacted Agency",
"redacted". Stdlib only.
"""

import re
import sys
from pathlib import Path

DEFAULT_DIR = Path(__file__).resolve().parent.parent / "tests" / "sources" / "fixtures"
PLACEHOLDERS = {"redacted agent", "redacted agency", "redacted", "redacted@example.com"}
_Q = r"(?:&quot;|\")"  # JSON may be HTML-escaped inside a data-page attribute
_IMAGE_TLDS = {"png", "jpg", "jpeg", "gif", "webp", "svg", "avif", "css", "js"}

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+\.)+([A-Za-z]{2,})")
_SEP = r"[\s.\-()]*"
# Any international number (+<country code>, at least 8 digits in all), a Lithuanian local one
# ("8 6xx xxxxx", "86xxxxxxx", "(8-6xx) xxxxx") and whatever follows tel:, wa.me/ or "whatsapp".
_PHONE_INTL = re.compile(rf"(?<![\w+])\+\d{_SEP}(?:\d{_SEP}){{7,}}")
_PHONE_LOCAL = re.compile(r"(?<![\w.,/=-])\(?8[\s-]?\)?[\s-]?6\d{2}\)?[\s-]?\d{2}[\s-]?\d{3}(?!\d)")
_PHONE_LINK = re.compile(r"(?:tel:|wa\.me/|whatsapp[\w:=/ ]{0,12}?)\s*(\+?[\d\s().\-]{7,})", re.I)
_PHONE_PLACEHOLDER = "37000000000"
_JSON_FIELD = re.compile(
    rf"{_Q}(seller|agent|broker|manager|consultant|author|author_name|owner|contact_person)"
    rf"{_Q}\s*:\s*{_Q}(.*?){_Q}",
    re.IGNORECASE,
)
_AUTHOR_SLUG = re.compile(r"/author/([^/\"'?#\s]+)")
_AUTHOR_NAME = re.compile(r'class="author-name"[^>]*>\s*([^<]*?)\s*<', re.DOTALL)
_WROTE = re.compile(r'kuriuos parašė ([^"]*)"')  # WordPress "view all posts written by X"
_PERSON_NAME = re.compile(
    r'itemtype="https?://schema\.org/Person"(.{0,1200}?)itemprop="name"[^>]*>\s*([^<]*?)\s*<',
    re.DOTALL,
)
_BROKER_TEXT = re.compile(  # "... KREIPTIS Į BROKERĮ JONĄ JONAITĮ", "brokere Jonas Jonaitis"
    r"\b(?:BROKERĮ|brokere)\s+(?!Redacted|REDACTED)[A-ZĄČĘĖĮŠŲŪŽ][\wĄČĘĖĮŠŲŪŽąčęėįšųūž]+\s+[A-ZĄČĘĖĮŠŲŪŽ]"
)
_SELLER_LINE = re.compile(r'truncate min-w-0">([^<]*)</div></section></a>')  # domoplius cards
_NONCE_JSON = re.compile(rf"{_Q}[A-Za-z_]*nonce[A-Za-z_]*{_Q}\s*:\s*{_Q}([^&\"]*){_Q}", re.I)
_NONCE_INPUT = re.compile(r'name="[a-z_]*nonce[a-z0-9_]*"[^>]*value="([^"]*)"')
_CSRF = re.compile(r'name="csrf-token" content="([^"]*)"')
_GOOGLE_KEY = re.compile(r"AIza[0-9A-Za-z_-]{20,}")


def _is_placeholder(value: str) -> bool:
    return value.strip().lower() in PLACEHOLDERS or value.strip() in ("", "&nbsp;", "null")


def scan_text(text: str) -> list[tuple[int, str]]:
    """(line number, rule) for every risky match in `text`."""
    found: list[tuple[int, str]] = []

    def hit(match: re.Match[str], rule: str) -> None:
        found.append((text.count("\n", 0, match.start()) + 1, rule))

    for m in _EMAIL.finditer(text):
        if m.group().lower() != "redacted@example.com" and m.group(2).lower() not in _IMAGE_TLDS:
            hit(m, "email")
    for pattern in (_PHONE_INTL, _PHONE_LOCAL, _PHONE_LINK):
        for m in pattern.finditer(text):
            digits = re.sub(r"\D", "", m.group(m.lastindex or 0))
            if len(digits) >= 8 and digits != _PHONE_PLACEHOLDER:
                hit(m, "phone")
    for m in _JSON_FIELD.finditer(text):
        if not _is_placeholder(m.group(2)):
            hit(m, f"field:{m.group(1).lower()}")
    for m in _AUTHOR_SLUG.finditer(text):
        if m.group(1) != "redacted":
            hit(m, "wordpress author slug")
    for m in _AUTHOR_NAME.finditer(text):
        if not _is_placeholder(m.group(1)):
            hit(m, "author-name")
    for m in _WROTE.finditer(text):
        if not _is_placeholder(m.group(1)):
            hit(m, "author link title")
    for m in _PERSON_NAME.finditer(text):
        if not _is_placeholder(m.group(2)):
            hit(m, "person itemprop=name")
    for m in _BROKER_TEXT.finditer(text):
        hit(m, "broker name in text")
    for m in _SELLER_LINE.finditer(text):
        if not _is_placeholder(m.group(1)):
            hit(m, "seller line")
    for pattern in (_NONCE_JSON, _NONCE_INPUT, _CSRF):
        for m in pattern.finditer(text):
            if m.group(1) != "redacted":
                hit(m, "nonce/csrf token")
    for m in _GOOGLE_KEY.finditer(text):
        hit(m, "google api key")
    return found


def main(argv: list[str]) -> int:
    roots = [Path(a) for a in argv] or [DEFAULT_DIR]
    findings = 0
    for root in roots:
        for path in sorted(p for p in root.rglob("*") if p.is_file()):
            for line, rule in scan_text(path.read_bytes().decode("utf-8", errors="replace")):
                print(f"{path}:{line}: {rule}")
                findings += 1
    if findings:
        print(f"{findings} finding(s): redact them before committing (docs/adding-a-source.md)")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
