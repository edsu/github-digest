"""Tests for assembling the digest and the command-line run."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from github_digest import digest as digest_mod
from github_digest.collect import build_entries
from github_digest.digest import (
    also_starred,
    build_parser,
    header,
    new_repos,
    run,
    to_html,
    unmentioned,
    validate,
)
from github_digest.github import GitHubClient, NewRepo, Repo, Star
from github_digest.history import digest_to_text
from github_digest.window import read_marker, write_marker

NOW = datetime.now(UTC).replace(microsecond=0)


def iso(d: datetime) -> str:
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


def repo(name: str, description: str = "", language: str | None = None) -> Repo:
    return Repo(
        full_name=name,
        url=f"https://github.com/{name}",
        description=description,
        language=language,
        topics=[],
        stars=10,
        pushed_at=None,
        owner=name.split("/")[0],
    )


# --- pieces ---


def test_unmentioned_case_insensitive():
    entries = build_entries(
        [
            Star("a", NOW, repo("Owner/One")),
            Star("a", NOW, repo("o/two")),
            Star("a", NOW, repo("o/three")),
        ],
        NOW - timedelta(days=1),
    )
    text = "See [owner/one](x) and https://github.com/o/two."
    assert [e.repo.full_name for e in unmentioned(text, entries)] == ["o/three"]


def test_also_starred_format():
    long = "x" * 150
    entries = build_entries(
        [
            Star("a", NOW, repo("o/desc", description=long)),
            Star("b", NOW, repo("o/desc", description=long)),
            Star("c", NOW - timedelta(hours=1), repo("o/lang", language="Rust")),
        ],
        NOW - timedelta(days=1),
    )
    assert also_starred([]) == ""
    lines = also_starred(entries).splitlines()
    assert lines[0] == "### Also starred"
    assert lines[2] == f"- [o/desc](https://github.com/o/desc) — {'x' * 100}… · a, b"
    assert lines[3] == "- [o/lang](https://github.com/o/lang) — Rust · c"


def test_header_counts():
    start = datetime(2026, 11, 8, 12, tzinfo=UTC)
    end = datetime(2026, 11, 11, 12, tzinfo=UTC)
    entries = build_entries(
        [
            Star("a", end, repo("o/x")),
            Star("b", end, repo("o/x")),
            Star("a", end, repo("o/y")),
            Star("z", start - timedelta(days=5), repo("o/y")),
        ],
        start,
    )
    assert header(start, end, entries) == (
        "# GitHub Digest — 2026-11-11\n\n*Nov 8 → Nov 11 · 3 stars · 2 repos · 2 people*"
    )


def test_header_singular():
    when = datetime(2026, 11, 11, 12, tzinfo=UTC)
    entries = build_entries([Star("a", when, repo("o/x"))], when)
    assert header(when, when, entries).endswith("· 1 star · 1 repo · 1 person*")


def test_header_new_repos():
    when = datetime(2026, 11, 11, 12, tzinfo=UTC)
    entries = build_entries([Star("a", when, repo("o/x"))], when)
    created = [NewRepo(when, repo("a/one")), NewRepo(when, repo("a/two"))]
    assert header(when, when, entries, created).endswith(
        "· 1 star · 1 repo · 1 person · 2 new repos*"
    )
    assert header(when, when, [], created[:1]).endswith(
        "· 0 stars · 0 repos · 0 people · 1 new repo*"
    )


def test_new_repos_format():
    t = datetime(2026, 11, 11, 12, tzinfo=UTC)
    created = [
        NewRepo(t, repo("zed/late", description="x" * 150)),
        NewRepo(t, repo("bob/second", description="Second")),
        NewRepo(t - timedelta(days=1), repo("bob/first")),
        NewRepo(t, repo("Carol/pandoc"), fork=True, parent=repo("jgm/pandoc")),
        NewRepo(
            t - timedelta(hours=1), repo("carol/gone", description="Orphan"), fork=True
        ),
    ]
    assert new_repos([]) == ""
    assert new_repos(created).splitlines() == [
        "### New repos",
        "",
        "- [bob/first](https://github.com/bob/first)",
        "- [bob/second](https://github.com/bob/second) — Second",
        "- [carol/gone](https://github.com/carol/gone) (fork) — Orphan",
        (
            "- [Carol/pandoc](https://github.com/Carol/pandoc)"
            " (fork of [jgm/pandoc](https://github.com/jgm/pandoc))"
        ),
        f"- [zed/late](https://github.com/zed/late) — {'x' * 100}…",
    ]


def test_parser_rejects_bad_since():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["--since", "nope"])


def test_validate_history_needs_archive_dir(tmp_path):
    parser = build_parser()
    error = validate(parser.parse_args(["--history", "2"]))
    assert error and "--archive-dir" in error
    error = validate(parser.parse_args(["--archive-dir", str(tmp_path / "nope")]))
    assert error and "not a directory" in error
    assert validate(parser.parse_args(["--archive-dir", str(tmp_path)])) is None


def test_round_trip_through_to_html():
    """A digest written as HTML, read back as history on the next run."""
    body = "### A Theme\n\nSee [o/x](https://github.com/o/x)."
    page = to_html(
        "# GitHub Digest — 2026-11-11\n\n*Nov 8 → Nov 11 · 3 stars · 2 repos · 2 people*"
        f"\n\n{body}\n\n---\n*Generated by `some/model`*",
        "GitHub Digest — 2026-11-11",
    )
    out = digest_to_text(page)
    assert "### A Theme" in out
    assert "[o/x](https://github.com/o/x)" in out
    assert "GitHub Digest" not in out
    assert "stars ·" not in out
    assert "Generated by" not in out


def test_history_leaves_out_new_repos():
    """New repos never go to the model, including through past digests."""
    md = (
        "# GitHub Digest — 2026-11-11\n\n"
        "*Nov 8 → Nov 11 · 3 stars · 2 repos · 2 people · 4 new repos*\n\n"
        "### A Theme\n\nSee [o/x](https://github.com/o/x).\n\n"
        "### New repos\n\n- [a/new](https://github.com/a/new) — Fresh\n\n"
        "---\n*Generated by `some/model`*\n"
    )
    for raw in (md, to_html(md, "GitHub Digest — 2026-11-11")):
        out = digest_to_text(raw)
        assert "### A Theme" in out
        assert "a/new" not in out
        assert "New repos" not in out
        assert "new repos" not in out


# --- run ---

STARS = {
    "alice": [
        (NOW - timedelta(hours=2), "o/linked"),
        (NOW - timedelta(hours=5), "o/quiet"),
        (NOW - timedelta(days=10), "o/ancient"),
    ],
    "bob": [(NOW - timedelta(days=20), "o/linked")],
}


def github_route(stars, repos=None):
    repos = repos or {}

    def route(req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if path == "/user":
            return httpx.Response(200, json={"login": "me"})
        if path == "/user/following":
            return httpx.Response(200, json=[{"login": u} for u in stars])
        if path.startswith("/users/") and path.endswith("/starred"):
            login = path.split("/")[2]
            items = [
                {
                    "starred_at": iso(when),
                    "repo": {
                        "full_name": name,
                        "html_url": f"https://github.com/{name}",
                        "description": f"About {name}",
                        "language": "Python",
                        "topics": [],
                        "stargazers_count": 3,
                        "pushed_at": None,
                        "owner": {"login": "o"},
                    },
                }
                for when, name in stars.get(login, [])
            ]
            return httpx.Response(200, json=items)
        if path.startswith("/users/") and path.endswith("/repos"):
            login = path.split("/")[2]
            items = [
                {
                    "full_name": f"{login}/{name}",
                    "html_url": f"https://github.com/{login}/{name}",
                    "description": f"New {name}",
                    "language": "Python",
                    "topics": [],
                    "stargazers_count": 0,
                    "pushed_at": None,
                    "created_at": iso(when),
                    "fork": False,
                    "owner": {"login": login},
                }
                for when, name in repos.get(login, [])
            ]
            return httpx.Response(200, json=items)
        if path.endswith("/readme"):
            return httpx.Response(200, text="# Readme")
        return httpx.Response(404, json={})

    return route


@pytest.fixture
def client():
    return GitHubClient("tok", transport=httpx.MockTransport(github_route(STARS)))


@pytest.fixture
def canned(monkeypatch):
    calls = []

    def fake_complete(model, system_prompt, user_prompt, api_base=None):
        calls.append((system_prompt, user_prompt))
        return "### Theme\n\nRead [o/linked](https://github.com/o/linked) (alice, bob)."

    monkeypatch.setattr(digest_mod, "complete", fake_complete)
    return calls


def args_for(tmp_path, *extra):
    return build_parser().parse_args(
        ["--quiet", "--output", str(tmp_path / "out.md"), *extra]
    )


async def test_run_writes_digest_and_marker(tmp_path, client, canned):
    state = tmp_path / "state.json"
    write_marker(state, NOW - timedelta(days=1))
    await run(args_for(tmp_path), client, NOW, state)

    out = (tmp_path / "out.md").read_text()
    assert out.startswith("# GitHub Digest — ")
    assert "· 2 stars · 2 repos · 1 person*" in out
    assert "Read [o/linked]" in out
    also = out[out.index("### Also starred") :]
    assert "[o/quiet](https://github.com/o/quiet) — About o/quiet · alice" in also
    assert "o/linked" not in also
    assert "o/ancient" not in out
    assert out.rstrip().endswith("*Generated by `anthropic/claude-sonnet-5`*")
    assert read_marker(state) == NOW - timedelta(hours=2)

    # bob's earlier star reached the model as a co-star, not as a repo of its own
    _, user_prompt = canned[0]
    assert "also starred earlier by: bob" in user_prompt
    assert "co-starred: yes" in user_prompt


async def test_run_since_does_not_move_marker(tmp_path, client, canned):
    state = tmp_path / "state.json"
    old = NOW - timedelta(days=1)
    write_marker(state, old)
    await run(args_for(tmp_path, "--since", "12h"), client, NOW, state)
    assert (tmp_path / "out.md").exists()
    assert read_marker(state) == old


async def test_run_no_stars_writes_nothing(tmp_path, canned):
    client = GitHubClient(
        "tok", transport=httpx.MockTransport(github_route({"alice": []}))
    )
    state = tmp_path / "state.json"
    await run(args_for(tmp_path), client, NOW, state)
    assert not (tmp_path / "out.md").exists()
    assert read_marker(state) is None
    assert canned == []


async def test_run_llm_failure_keeps_marker(tmp_path, client, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("model fell over")

    monkeypatch.setattr(digest_mod, "complete", boom)
    state = tmp_path / "state.json"
    old = NOW - timedelta(days=1)
    write_marker(state, old)
    with pytest.raises(SystemExit) as e:
        await run(args_for(tmp_path), client, NOW, state)
    assert e.value.code == 1
    assert not (tmp_path / "out.md").exists()
    assert read_marker(state) == old


async def test_run_print_prompt_writes_nothing(tmp_path, client, canned, capsys):
    state = tmp_path / "state.json"
    await run(args_for(tmp_path, "--print-prompt"), client, NOW, state)
    printed = capsys.readouterr().out
    assert "=== SYSTEM PROMPT ===" in printed
    assert "## o/linked" in printed
    assert not (tmp_path / "out.md").exists()
    assert read_marker(state) is None
    assert canned == []


async def test_run_interests_reach_the_model(tmp_path, client, canned):
    interests = tmp_path / "interests.md"
    interests.write_text("- web archiving, digital libraries\n")
    await run(
        args_for(tmp_path, "--interests", str(interests)), client, NOW, tmp_path / "s"
    )
    system_prompt, _ = canned[0]
    assert "web archiving, digital libraries" in system_prompt


async def test_run_html_output(tmp_path, client, canned):
    args = build_parser().parse_args(
        ["--quiet", "--html", "--output", str(tmp_path / "out.html")]
    )
    await run(args, client, NOW, tmp_path / "state.json")
    assert (tmp_path / "out.html").read_text().startswith("<!DOCTYPE html>")


async def test_run_shortens_readmes_to_fit(tmp_path, client, canned, monkeypatch):
    monkeypatch.setattr(digest_mod, "PROMPT_BUDGET", 6)  # two READMEs, 3 chars each
    await run(args_for(tmp_path), client, NOW, tmp_path / "state.json")
    _, user_prompt = canned[0]
    assert "<readme>\n# R\n</readme>" in user_prompt


def test_unmentioned_needs_whole_name():
    entries = build_entries(
        [
            Star("a", NOW, repo("simonw/llm")),
            Star("a", NOW, repo("simonw/llm-anthropic")),
        ],
        NOW - timedelta(days=1),
    )
    text = "Try [simonw/llm-anthropic](https://github.com/simonw/llm-anthropic)."
    assert [e.repo.full_name for e in unmentioned(text, entries)] == ["simonw/llm"]


def test_complete_rejects_unexpected_response(monkeypatch):
    monkeypatch.setattr(digest_mod.litellm, "completion", lambda **kw: object())
    with pytest.raises(TypeError):
        digest_mod.complete("m", "s", "u")


async def test_second_run_with_nothing_new_writes_nothing(tmp_path, client, canned):
    state = tmp_path / "state.json"
    write_marker(state, NOW - timedelta(days=1))
    await run(args_for(tmp_path), client, NOW, state)
    (tmp_path / "out.md").unlink()
    later = NOW + timedelta(hours=1)
    await run(args_for(tmp_path), client, later, state)
    assert not (tmp_path / "out.md").exists()
    assert len(canned) == 1


async def test_default_output_is_not_overwritten(tmp_path, client, canned, monkeypatch):
    monkeypatch.chdir(tmp_path)
    args = build_parser().parse_args(["--quiet"])
    date = NOW.astimezone().strftime("%Y-%m-%d")
    first = tmp_path / f"github-digest-{date}.md"
    first.write_text("morning")
    await run(args, client, NOW, tmp_path / "state.json")
    assert first.read_text() == "morning"
    assert (tmp_path / f"github-digest-{date}-2.md").exists()


REPOS = {
    "alice": [(NOW - timedelta(hours=1), "fresh"), (NOW - timedelta(days=3), "old")]
}


async def test_run_lists_new_repos_and_marks_newest(tmp_path, canned):
    client = GitHubClient(
        "tok", transport=httpx.MockTransport(github_route(STARS, REPOS))
    )
    state = tmp_path / "state.json"
    write_marker(state, NOW - timedelta(days=1))
    await run(args_for(tmp_path), client, NOW, state)

    out = (tmp_path / "out.md").read_text()
    assert "· 1 person · 1 new repo*" in out
    section = out[out.index("### New repos") : out.index("---")]
    assert "- [alice/fresh](https://github.com/alice/fresh) — New fresh" in section
    assert "alice/old" not in out
    assert out.index("### Also starred") < out.index("### New repos")
    # newer than the newest star, so the next run must start after it
    assert read_marker(state) == NOW - timedelta(hours=1)
    _, user_prompt = canned[0]
    assert "alice/fresh" not in user_prompt


async def test_run_new_repos_only_skips_the_model(tmp_path, canned):
    client = GitHubClient(
        "tok", transport=httpx.MockTransport(github_route({"alice": []}, REPOS))
    )
    state = tmp_path / "state.json"
    write_marker(state, NOW - timedelta(days=1))
    await run(args_for(tmp_path), client, NOW, state)

    out = (tmp_path / "out.md").read_text()
    assert "· 0 stars · 0 repos · 0 people · 1 new repo*" in out
    assert "[alice/fresh]" in out
    assert "Generated by" not in out
    assert canned == []
    assert read_marker(state) == NOW - timedelta(hours=1)
