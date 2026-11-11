"""Tests for the system and user prompts."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from github_digest.collect import build_entries
from github_digest.github import Repo, Star
from github_digest.prompt import (
    HISTORY_GUIDANCE,
    NO_INTERESTS_GUIDANCE,
    SYSTEM_PROMPT,
    build_prompt,
    full_system_prompt,
)

NOW = datetime(2026, 11, 11, 12, tzinfo=UTC)
START = NOW - timedelta(days=3)


def repo(name: str, **kw) -> Repo:
    base = Repo(
        full_name=name,
        url=f"https://github.com/{name}",
        description="",
        language=None,
        topics=[],
        stars=5,
        pushed_at=None,
        owner=name.split("/")[0],
    )
    return replace(base, **kw)


def star(login: str, r: Repo, when: datetime) -> Star:
    return Star(login, when, r)


def test_full_system_prompt_variants():
    with_interests = full_system_prompt(SYSTEM_PROMPT, "web archiving", [])
    assert with_interests.startswith(SYSTEM_PROMPT)
    assert "web archiving" in with_interests
    assert NO_INTERESTS_GUIDANCE not in with_interests
    assert HISTORY_GUIDANCE not in with_interests

    without = full_system_prompt(SYSTEM_PROMPT, None, [("2026-11-08", "x")])
    assert NO_INTERESTS_GUIDANCE in without
    assert HISTORY_GUIDANCE in without


def test_build_prompt_entry_block():
    r = repo(
        "edsu/fonts",
        description="Font previews",
        language="Python",
        topics=["fonts", "typography"],
        stars=1846,
        pushed_at=datetime(2026, 11, 1, 12, tzinfo=UTC),
        readme="[![CI](b.svg)](x)\n# Fonts\n\nLots of fonts here.",
    )
    entries = build_entries(
        [
            star("alice", r, datetime(2026, 11, 10, 9, tzinfo=UTC)),
            star("bob", r, datetime(2026, 11, 9, 9, tzinfo=UTC)),
            star("carol", r, datetime(2026, 10, 20, 9, tzinfo=UTC)),
        ],
        START,
    )
    out = build_prompt(entries, START, NOW, 12, "edsu", [])
    block = out[out.index("## edsu/fonts") :]
    assert block.splitlines() == [
        "## edsu/fonts",
        "url: https://github.com/edsu/fonts",
        "Python · ★1,846 · last push 2026-11-01 · topics: fonts, typography",
        "description: Font previews",
        "starred by: bob (2026-11-09), alice (2026-11-10)",
        "also starred earlier by: carol (2026-10-20)",
        "co-starred: yes",
        "your own repo",
        "<readme>",
        "# Fonts",  # badge line cleaned away, then cut to 12 characters
        "",
        "Lot",
        "</readme>",
    ]


def test_build_prompt_minimal_entry():
    r = repo("o/plain", readme="Hello")
    entries = build_entries([star("dave", r, NOW - timedelta(hours=1))], START)
    out = build_prompt(entries, START, NOW, 0, "edsu", [])
    block = out[out.index("## o/plain") :]
    assert block.splitlines() == [
        "## o/plain",
        "url: https://github.com/o/plain",
        "★5",
        "starred by: dave (2026-11-11)",
    ]


def test_build_prompt_history_block():
    r = repo("o/x")
    entries = build_entries([star("a", r, NOW)], START)
    out = build_prompt(entries, START, NOW, 100, "me", [("2026-11-08", "## Old")])
    assert out.index("<previous_digests>") < out.index("## o/x")
    assert '<digest date="2026-11-08">' in out
    assert "</previous_digests>" in out


def test_star_counts_line_sorted():
    a, b = repo("o/a"), repo("o/b")
    entries = build_entries(
        [star("x", a, NOW), star("y", a, NOW), star("y", b, NOW)], START
    )
    out = build_prompt(entries, START, NOW, 100, "me", [])
    assert (
        "2 repos starred by people you follow between 2026-11-08 and 2026-11-11" in out
    )
    assert "Stars per person: y 2, x 1" in out


def test_readme_is_fenced_from_entry_headings():
    r = repo("o/x", readme="# X\n\n## Usage\n\nRun it.")
    entries = build_entries([star("a", r, NOW)], START)
    out = build_prompt(entries, START, NOW, 1000, "me", [])
    assert "<readme>\n# X\n\n## Usage\n\nRun it.\n</readme>" in out
