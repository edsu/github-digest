"""Tests for the GitHub API client."""

import subprocess
import time
from datetime import UTC, datetime

import httpx
import pytest

from github_digest.github import (
    GitHubClient,
    RateLimitError,
    TokenError,
    get_token,
)


def star_item(full_name: str, starred_at: str, **repo) -> dict:
    owner = full_name.split("/")[0]
    return {
        "starred_at": starred_at,
        "repo": {
            "full_name": full_name,
            "html_url": f"https://github.com/{full_name}",
            "description": "A thing",
            "language": "Python",
            "topics": ["a", "b"],
            "stargazers_count": 42,
            "pushed_at": "2026-11-01T00:00:00Z",
            "owner": {"login": owner},
        }
        | repo,
    }


class Recorder:
    """A MockTransport handler that answers from a routing function and logs requests."""

    def __init__(self, route):
        self.route = route
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.route(request)


def make_client(route, sleep=None) -> tuple[GitHubClient, Recorder]:
    rec = Recorder(route)
    kwargs = {"sleep": sleep} if sleep else {}
    return GitHubClient("tok", transport=httpx.MockTransport(rec), **kwargs), rec


async def test_following_paginates():
    def route(req):
        if req.url.params.get("page") == "2":
            return httpx.Response(200, json=[{"login": "c"}])
        nxt = "https://api.github.com/user/following?per_page=100&page=2"
        return httpx.Response(
            200,
            json=[{"login": "a"}, {"login": "b"}],
            headers={"link": f'<{nxt}>; rel="next"'},
        )

    client, rec = make_client(route)
    assert await client.following() == ["a", "b", "c"]
    assert rec.requests[0].headers["authorization"] == "Bearer tok"


async def test_starred_since_stops_at_cutoff():
    def route(req):
        if req.url.params.get("page") == "2":
            raise AssertionError("page 2 should not be requested")
        nxt = "https://api.github.com/users/alice/starred?page=2"
        return httpx.Response(
            200,
            json=[
                star_item("o/new", "2026-11-10T00:00:00Z"),
                star_item("o/old", "2026-11-01T00:00:00Z"),
            ],
            headers={"link": f'<{nxt}>; rel="next"'},
        )

    client, rec = make_client(route)
    stars = await client.starred_since("alice", datetime(2026, 11, 5, tzinfo=UTC))
    assert [s.repo.full_name for s in stars] == ["o/new"]
    assert stars[0].login == "alice"
    assert stars[0].starred_at == datetime(2026, 11, 10, tzinfo=UTC)
    req = rec.requests[0]
    assert req.url.path == "/users/alice/starred"
    assert req.headers["accept"] == "application/vnd.github.star+json"
    assert req.url.params["sort"] == "created"
    assert req.url.params["direction"] == "desc"


async def test_starred_since_parses_repo():
    def route(req):
        return httpx.Response(
            200,
            json=[
                star_item("o/r", "2026-11-10T00:00:00Z", description=None, topics=None)
            ],
        )

    client, _ = make_client(route)
    [star] = await client.starred_since("alice", datetime(2026, 11, 5, tzinfo=UTC))
    r = star.repo
    assert r.full_name == "o/r"
    assert r.url == "https://github.com/o/r"
    assert r.description == ""
    assert r.topics == []
    assert r.language == "Python"
    assert r.stars == 42
    assert r.pushed_at == datetime(2026, 11, 1, tzinfo=UTC)
    assert r.owner == "o"
    assert r.readme == ""


async def test_starred_since_404_returns_empty():
    client, _ = make_client(lambda req: httpx.Response(404, json={}))
    assert await client.starred_since("gone", datetime(2026, 11, 5, tzinfo=UTC)) == []


async def test_readme_raw_and_404():
    def route(req):
        if req.url.path == "/repos/o/r/readme":
            assert req.headers["accept"] == "application/vnd.github.raw"
            return httpx.Response(200, text="# Hello")
        return httpx.Response(404, json={})

    client, _ = make_client(route)
    assert await client.readme("o/r") == "# Hello"
    assert await client.readme("o/none") == ""


async def test_retries_after_rate_limit():
    responses = [
        httpx.Response(429, headers={"retry-after": "2"}),
        httpx.Response(200, json={"login": "me"}),
    ]
    slept = []

    async def fake_sleep(s):
        slept.append(s)

    client, _ = make_client(lambda req: responses.pop(0), sleep=fake_sleep)
    assert await client.viewer() == "me"
    assert slept == [2.0]


async def test_rate_limit_far_reset_raises():
    reset = str(int(time.time()) + 3600)
    client, _ = make_client(
        lambda req: httpx.Response(
            403,
            headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": reset},
        )
    )
    with pytest.raises(RateLimitError, match="resets at"):
        await client.viewer()


async def test_unauthorized_raises_token_error():
    client, _ = make_client(lambda req: httpx.Response(401, json={}))
    with pytest.raises(TokenError):
        await client.viewer()


def test_get_token_prefers_env(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "abc")

    def boom(*a, **k):
        raise AssertionError("gh should not be called")

    monkeypatch.setattr(subprocess, "run", boom)
    assert get_token() == "abc"


def test_get_token_no_gh(monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)

    def missing(*a, **k):
        raise FileNotFoundError("gh")

    monkeypatch.setattr(subprocess, "run", missing)
    with pytest.raises(TokenError, match="GITHUB_TOKEN"):
        get_token()


async def test_retries_server_errors():
    responses = [
        httpx.Response(502),
        httpx.Response(200, json={"login": "me"}),
    ]
    slept = []

    async def fake_sleep(s):
        slept.append(s)

    client, _ = make_client(lambda req: responses.pop(0), sleep=fake_sleep)
    assert await client.viewer() == "me"
    assert len(slept) == 1


async def test_retries_network_errors():
    calls = []

    def route(req):
        calls.append(req)
        if len(calls) == 1:
            raise httpx.ConnectError("boom", request=req)
        return httpx.Response(200, json={"login": "me"})

    async def fake_sleep(s):
        pass

    client, _ = make_client(route, sleep=fake_sleep)
    assert await client.viewer() == "me"


async def test_readme_failure_degrades_to_empty():
    async def fake_sleep(s):
        pass

    client, _ = make_client(lambda req: httpx.Response(500), sleep=fake_sleep)
    assert await client.readme("o/r") == ""


async def test_secondary_rate_limit_without_headers():
    responses = [
        httpx.Response(
            403,
            headers={"x-ratelimit-remaining": "4000"},
            json={"message": "You have exceeded a secondary rate limit."},
        ),
        httpx.Response(200, json={"login": "me"}),
    ]
    slept = []

    async def fake_sleep(s):
        slept.append(s)

    client, _ = make_client(lambda req: responses.pop(0), sleep=fake_sleep)
    assert await client.viewer() == "me"
    assert slept == [60.0]


async def test_bare_429_backs_off_then_gives_up():
    slept = []

    async def fake_sleep(s):
        slept.append(s)

    client, _ = make_client(lambda req: httpx.Response(429), sleep=fake_sleep)
    with pytest.raises(RateLimitError):
        await client.viewer()
    assert slept == [60.0]


def repo_item(full_name: str, created_at: str, **fields) -> dict:
    return (
        star_item(full_name, created_at)["repo"]
        | {
            "created_at": created_at,
            "fork": False,
        }
        | fields
    )


async def test_created_since_stops_at_cutoff():
    def route(req):
        if req.url.params.get("page") == "2":
            raise AssertionError("page 2 should not be requested")
        nxt = "https://api.github.com/users/alice/repos?page=2"
        return httpx.Response(
            200,
            json=[
                repo_item("alice/new", "2026-11-10T00:00:00Z"),
                repo_item("alice/old", "2026-11-01T00:00:00Z"),
            ],
            headers={"link": f'<{nxt}>; rel="next"'},
        )

    client, rec = make_client(route)
    created = await client.created_since("alice", datetime(2026, 11, 5, tzinfo=UTC))
    assert [c.repo.full_name for c in created] == ["alice/new"]
    assert created[0].created_at == datetime(2026, 11, 10, tzinfo=UTC)
    assert created[0].parent is None
    req = rec.requests[0]
    assert req.url.path == "/users/alice/repos"
    assert req.url.params["sort"] == "created"
    assert req.url.params["direction"] == "desc"


async def test_created_since_finds_fork_parent():
    def route(req):
        if req.url.path == "/users/alice/repos":
            return httpx.Response(
                200, json=[repo_item("alice/pandoc", "2026-11-10T00:00:00Z", fork=True)]
            )
        if req.url.path == "/repos/alice/pandoc":
            return httpx.Response(
                200,
                json=repo_item("alice/pandoc", "2026-11-10T00:00:00Z", fork=True)
                | {"parent": repo_item("jgm/pandoc", "2006-01-01T00:00:00Z")},
            )
        return httpx.Response(404, json={})

    client, _ = make_client(route)
    [c] = await client.created_since("alice", datetime(2026, 11, 5, tzinfo=UTC))
    assert c.parent is not None
    assert c.parent.full_name == "jgm/pandoc"
    assert c.parent.url == "https://github.com/jgm/pandoc"


async def test_created_since_fork_parent_failure_degrades():
    async def fake_sleep(s):
        pass

    def route(req):
        if req.url.path == "/users/alice/repos":
            return httpx.Response(
                200, json=[repo_item("alice/pandoc", "2026-11-10T00:00:00Z", fork=True)]
            )
        return httpx.Response(500)

    client, _ = make_client(route, sleep=fake_sleep)
    [c] = await client.created_since("alice", datetime(2026, 11, 5, tzinfo=UTC))
    assert c.fork
    assert c.parent is None


async def test_created_since_404_returns_empty():
    client, _ = make_client(lambda req: httpx.Response(404, json={}))
    assert await client.created_since("gone", datetime(2026, 11, 5, tzinfo=UTC)) == []
