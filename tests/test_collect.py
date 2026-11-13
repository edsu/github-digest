"""Tests for grouping stars into per-repo entries."""

from datetime import UTC, datetime, timedelta

from github_digest.collect import (
    build_entries,
    clean_readme,
    fit_readme_length,
    newest_seen,
    star_counts,
)
from github_digest.github import NewRepo, Repo, Star

NOW = datetime(2026, 11, 11, 12, tzinfo=UTC)
START = NOW - timedelta(days=3)


def repo(name: str) -> Repo:
    return Repo(
        full_name=name,
        url=f"https://github.com/{name}",
        description="",
        language=None,
        topics=[],
        stars=1,
        pushed_at=None,
        owner=name.split("/")[0],
    )


def star(login: str, name: str, days_ago: float) -> Star:
    return Star(login, NOW - timedelta(days=days_ago), repo(name))


def test_build_entries_window_and_costar():
    stars = [
        star("alice", "o/x", 1),
        star("bob", "o/x", 20),
        star("carol", "o/y", 10),
        star("dave", "o/z", 0.5),
    ]
    entries = build_entries(stars, START)
    assert [e.repo.full_name for e in entries] == ["o/x", "o/z"]
    x = entries[0]
    assert x.costarred
    assert x.starrers == ["alice", "bob"]
    assert [s.login for s in x.in_window] == ["alice"]
    assert [s.login for s in x.earlier] == ["bob"]
    assert not entries[1].costarred


def test_build_entries_dedupes_same_person():
    s = star("alice", "o/x", 1)
    [entry] = build_entries([s, s], START)
    assert entry.starrers == ["alice"]
    assert not entry.costarred


def test_order_costarred_then_newest():
    stars = [
        star("a", "o/old", 2),
        star("b", "o/new", 0.1),
        star("c", "o/shared", 2.5),
        star("d", "o/shared", 2.9),
    ]
    names = [e.repo.full_name for e in build_entries(stars, START)]
    assert names == ["o/shared", "o/new", "o/old"]


def test_star_counts():
    stars = [
        star("alice", "o/x", 1),
        star("alice", "o/y", 2),
        star("bob", "o/x", 0.5),
        star("carol", "o/x", 10),
    ]
    entries = build_entries(stars, START)
    assert star_counts(entries) == {"alice": 2, "bob": 1}


def test_newest_seen_across_stars_and_new_repos():
    entries = build_entries([star("alice", "o/x", 1), star("bob", "o/y", 2)], START)
    created = [NewRepo(NOW - timedelta(hours=1), repo("alice/new"))]
    assert newest_seen(entries, []) == NOW - timedelta(days=1)
    assert newest_seen(entries, created) == NOW - timedelta(hours=1)
    assert newest_seen([], created) == NOW - timedelta(hours=1)


def test_starrers_in_window_first_in_order():
    stars = [
        star("late", "o/x", 0.5),
        star("early", "o/x", 2),
        star("before", "o/x", 9),
    ]
    [entry] = build_entries(stars, START)
    assert entry.starrers == ["early", "late", "before"]


def test_clean_readme_drops_badges():
    text = (
        "[![CI](https://x/b.svg)](https://x)\n![logo](l.png)\n<img src=a.png>\n"
        "# Title\n\n\n\nSome <b>bold</b> text"
    )
    assert clean_readme(text) == "# Title\n\nSome bold text"


def test_fit_readme_length():
    assert fit_readme_length([100, 100], 2000, budget=1000) == 2000
    assert fit_readme_length([3000, 3000, 10], 2000, budget=2010) == 1000
    assert fit_readme_length([5000] * 4, 2000, budget=0) == 0


def test_same_person_same_moment_different_repos_kept():
    # Star equality ignores the repo, so dedupe must key on the repo name too
    when = NOW - timedelta(days=1)
    stars = [Star("y", when, repo("o/a")), Star("y", when, repo("o/b"))]
    assert sorted(e.repo.full_name for e in build_entries(stars, START)) == [
        "o/a",
        "o/b",
    ]
