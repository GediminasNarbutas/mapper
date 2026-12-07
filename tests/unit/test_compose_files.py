"""docker-compose.release.yml (published image) must differ from docker-compose.yml (build from
source) only in where the image comes from, so the hardening and limits cannot drift apart."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _service_lines(name: str) -> list[str]:
    text = (ROOT / name).read_text(encoding="utf-8")
    return [ln for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")]


def _without_image_source(lines: list[str]) -> list[str]:
    """Drop `image:`, `pull_policy:` and the whole `build:` block (its indented children)."""
    out, skip_indent = [], None
    for ln in lines:
        indent = len(ln) - len(ln.lstrip())
        if skip_indent is not None:
            if indent > skip_indent:
                continue
            skip_indent = None
        key = ln.strip().split(":")[0]
        if key == "build":
            skip_indent = indent
            continue
        if key in ("image", "pull_policy"):
            continue
        out.append(ln)
    return out


def test_release_file_matches_build_file_except_for_the_image():
    build = _without_image_source(_service_lines("docker-compose.yml"))
    release = _without_image_source(_service_lines("docker-compose.release.yml"))
    assert release == build


def test_release_file_pulls_the_published_image_and_does_not_build():
    text = (ROOT / "docker-compose.release.yml").read_text(encoding="utf-8")
    assert "image: ghcr.io/gediminasnarbutas/mapper:${MAPPER_VERSION:-latest}" in text
    assert "\n    build:" not in text
