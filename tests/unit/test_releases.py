"""Versions and patch notes (releases.py): a deploy can't forget its notes."""

import tomllib
from pathlib import Path

import pytest

from eventer_agent import __version__
from eventer_agent.releases import RELEASES, last_notes, newest, notes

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

    assert (guest == release.everyone["en"], host.startswith(guest), "/newevent" in host) == (
        True,
        True,
        True,
    )


def test_the_notes_fit_one_telegram_message() -> None:
    assert all(
        len(notes(r, lang, host=True)) < 4000  # type: ignore[arg-type]
        for r in RELEASES
        if r.notify
        for lang in ("en", "he", "ru")
    )
