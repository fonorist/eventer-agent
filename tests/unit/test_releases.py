"""Versions and patch notes (releases.py): a deploy can't forget its notes."""

import tomllib
from html.parser import HTMLParser
from pathlib import Path

import pytest

from eventer_agent import __version__
from eventer_agent.bot.render import TELEGRAM_LIMIT, utf16_len
from eventer_agent.releases import RELEASES, last_notes, newest, notes
from eventer_agent.reminders import marked

ROOT = Path(__file__).resolve().parents[2]


def test_the_package_version_has_a_release_and_matches_pyproject() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    assert (newest().version, pyproject["project"]["version"]) == (__version__, __version__)


def test_versions_are_unique_and_in_order() -> None:
    versions = [tuple(int(n) for n in r.version.split(".")) for r in RELEASES]

    assert versions == sorted(set(versions))


@pytest.mark.parametrize("lang", ["en", "he", "ru"])
def test_every_release_with_notes_has_them_in_every_language(lang: str) -> None:
    missing = [r.version for r in RELEASES if r.notify and not r.everyone.get(lang)]  # type: ignore[call-overload]

    assert missing == []


def test_the_hosts_part_is_only_for_hosts() -> None:
    release = last_notes()

    guest, host = notes(release, "en", host=False), notes(release, "en", host=True)

    assert (
        guest == marked(release.everyone["en"], "en"),
        host.startswith(guest),
        "/newevent" in host,
    ) == (
        True,
        True,
        True,
    )


def test_each_releases_notes_fit_one_telegram_message() -> None:
    """Each release is its own message (announce.py) and isn't split: over Telegram's limit
    it would fail on every run. Counted like Telegram (UTF-16), tags included (safe side)."""
    too_long = [
        (r.version, lang)
        for r in RELEASES
        if r.notify
        for lang in ("en", "he", "ru")
        if utf16_len(notes(r, lang, host=True)) > TELEGRAM_LIMIT  # type: ignore[arg-type]
    ]
    assert too_long == []


def test_plain_notes_are_what_a_person_reads() -> None:
    from eventer_agent.announce import plain

    assert plain("<b>Hi</b> &amp; <i>add Despacito</i>") == "Hi & add Despacito"


class _Tags(HTMLParser):
    """Telegram's HTML: only these tags, each closed, no stray < or &."""

    ALLOWED = frozenset({"b", "i", "blockquote"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.open: list[str] = []
        self.problems: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag not in self.ALLOWED or attrs:
            self.problems.append(f"<{tag}>")
        self.open.append(tag)

    def handle_endtag(self, tag: str) -> None:
        if not self.open or self.open.pop() != tag:
            self.problems.append(f"</{tag}>")

    def handle_entityref(self, name: str) -> None:
        self.problems.append(f"&{name};")


@pytest.mark.parametrize("lang", ["en", "he", "ru"])
def test_the_notes_are_telegram_html_that_parses(lang: str) -> None:
    """A wrong tag makes Telegram refuse the whole message (every guest gets nothing)."""
    for release in RELEASES:
        if not release.notify:
            continue
        parser = _Tags()
        parser.feed(notes(release, lang, host=True))  # type: ignore[arg-type]
        assert (parser.problems, parser.open) == ([], []), release.version


@pytest.mark.parametrize(("lang", "mark"), [("he", "\u200f"), ("en", "\u200e"), ("ru", "\u200e")])
def test_every_line_of_the_notes_starts_with_its_direction_mark(lang: str, mark: str) -> None:
    """Review: "🎉 EventerBot 0.2.0 – מה חדש" starts with Latin letters and read left to right."""
    text = notes(last_notes(), lang, host=True)  # type: ignore[arg-type]

    assert all(line.startswith(mark) for line in text.split("\n") if line)
