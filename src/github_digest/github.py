"""A small async client for the parts of the GitHub API the digest needs."""

import asyncio
import logging
import os
import subprocess
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime

import httpx

logger = logging.getLogger(__name__)

API = "https://api.github.com"
MAX_ATTEMPTS = 3
# Waiting longer than this for a rate limit to reset is worse than stopping and
# saying when to try again.
MAX_WAIT = 60


class TokenError(Exception):
    pass


class RateLimitError(Exception):
    pass


@dataclass
class Repo:
    full_name: str
    url: str
    description: str
    language: str | None
    topics: list[str]
    stars: int
    pushed_at: datetime | None
    owner: str
    readme: str = ""


@dataclass(frozen=True)
class Star:
    login: str
    starred_at: datetime
    repo: Repo = field(compare=False)


@dataclass
class NewRepo:
    created_at: datetime
    repo: Repo
    fork: bool = False
    parent: Repo | None = None


def get_token() -> str:
    """GITHUB_TOKEN if set, otherwise whatever `gh` is logged in as."""
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        return token
    try:
        result = subprocess.run(
            ["gh", "auth", "token"], capture_output=True, text=True, check=True
        )
    except (OSError, subprocess.CalledProcessError):
        result = None
    if result and result.stdout.strip():
        return result.stdout.strip()
    raise TokenError("set GITHUB_TOKEN or run `gh auth login`")


def _time(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s) if s else None


def _repo(data: dict) -> Repo:
    return Repo(
        full_name=data["full_name"],
        url=data["html_url"],
        description=data.get("description") or "",
        language=data.get("language"),
        topics=data.get("topics") or [],
        stars=data.get("stargazers_count") or 0,
        pushed_at=_time(data.get("pushed_at")),
        owner=data["owner"]["login"],
    )


def _rate_limit_wait(r: httpx.Response, attempt: int) -> float | None:
    """Seconds to wait if `r` is a rate-limit response, else None.

    Secondary rate limits are a 403 that may carry neither header; GitHub's
    advice then is to wait at least a minute, longer on each retry.
    """
    limited = r.status_code == 429 or (
        r.status_code == 403
        and (
            r.headers.get("x-ratelimit-remaining") == "0"
            or "retry-after" in r.headers
            or "rate limit" in r.text.lower()
        )
    )
    if not limited:
        return None
    try:
        return float(r.headers["retry-after"])
    except (KeyError, ValueError):
        pass
    if (
        r.headers.get("x-ratelimit-remaining") == "0"
        and "x-ratelimit-reset" in r.headers
    ):
        return max(int(r.headers["x-ratelimit-reset"]) - time.time(), 0)
    return 60.0 * 2 ** (attempt - 1)


class GitHubClient:
    def __init__(
        self,
        token: str,
        transport: httpx.AsyncBaseTransport | None = None,
        concurrency: int = 8,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._client = httpx.AsyncClient(
            base_url=API,
            transport=transport,
            timeout=30,
            headers={
                "Authorization": f"Bearer {token}",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        self._limit = asyncio.Semaphore(concurrency)
        self._sleep = sleep

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _get(
        self,
        url: str,
        params: dict | None = None,
        accept: str = "application/vnd.github+json",
    ) -> httpx.Response:
        """GET with retries for rate limits, server errors and network errors.

        A server error that persists is returned for the caller to judge; a
        network error that persists is raised.
        """
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                async with self._limit:
                    r = await self._client.get(
                        url, params=params, headers={"Accept": accept}
                    )
            except httpx.TransportError as e:
                if attempt == MAX_ATTEMPTS:
                    raise
                logger.warning("%s on %s, retrying", type(e).__name__, url)
                await self._sleep(2**attempt)
                continue
            if r.status_code == 401:
                raise TokenError("GitHub rejected the token")
            if r.status_code >= 500:
                if attempt == MAX_ATTEMPTS:
                    return r
                logger.warning("%s on %s, retrying", r.status_code, url)
                await self._sleep(2**attempt)
                continue
            wait = _rate_limit_wait(r, attempt)
            if wait is None:
                return r
            if wait > MAX_WAIT or attempt == MAX_ATTEMPTS:
                resets = datetime.fromtimestamp(time.time() + wait).strftime("%H:%M")
                raise RateLimitError(f"GitHub rate limit reached; resets at {resets}")
            logger.warning("rate limited on %s, waiting %.0fs", url, wait)
            await self._sleep(wait)
        raise AssertionError("unreachable")

    async def viewer(self) -> str:
        r = await self._get("/user")
        r.raise_for_status()
        return r.json()["login"]

    async def following(self) -> list[str]:
        logins = []
        url: str | None = "/user/following"
        params: dict | None = {"per_page": 100}
        while url:
            r = await self._get(url, params)
            r.raise_for_status()
            logins += [u["login"] for u in r.json()]
            url = r.links.get("next", {}).get("url")
            params = None  # the next link carries its own query
        return logins

    async def starred_since(self, login: str, since: datetime) -> list[Star]:
        """Stars `login` made at or after `since`, newest first.

        Starred lists are sorted newest first, so paging stops at the first page
        that reaches back past `since`. A 404 means the account is gone.
        """
        stars: list[Star] = []
        url: str | None = f"/users/{login}/starred"
        params: dict | None = {"sort": "created", "direction": "desc", "per_page": 100}
        while url:
            r = await self._get(url, params, "application/vnd.github.star+json")
            if r.status_code == 404:
                return []
            r.raise_for_status()
            items = r.json()
            for item in items:
                when = datetime.fromisoformat(item["starred_at"])
                if when >= since:
                    stars.append(Star(login, when, _repo(item["repo"])))
            if not items or datetime.fromisoformat(items[-1]["starred_at"]) < since:
                break
            url = r.links.get("next", {}).get("url")
            params = None
        return stars

    async def created_since(self, login: str, since: datetime) -> list[NewRepo]:
        """Public repos `login` owns that were created at or after `since`, newest first.

        Paging stops as in starred_since. Forks get their parent looked up.
        """
        created: list[NewRepo] = []
        url: str | None = f"/users/{login}/repos"
        params: dict | None = {"sort": "created", "direction": "desc", "per_page": 100}
        while url:
            r = await self._get(url, params)
            if r.status_code == 404:
                return []
            r.raise_for_status()
            items = r.json()
            for item in items:
                when = datetime.fromisoformat(item["created_at"])
                if when >= since:
                    created.append(NewRepo(when, _repo(item), bool(item.get("fork"))))
            if not items or datetime.fromisoformat(items[-1]["created_at"]) < since:
                break
            url = r.links.get("next", {}).get("url")
            params = None
        forks = [c for c in created if c.fork]
        parents = await asyncio.gather(*(self._parent(c.repo.full_name) for c in forks))
        for c, parent in zip(forks, parents, strict=True):
            c.parent = parent
        return created

    async def _parent(self, full_name: str) -> Repo | None:
        """The repo a fork was forked from, or None if it can't be fetched.

        As with READMEs, one failed lookup shouldn't cost the whole digest.
        """
        try:
            r = await self._get(f"/repos/{full_name}")
        except httpx.TransportError as e:
            logger.warning("no parent for %s: %s", full_name, e)
            return None
        if r.status_code != 200 or "parent" not in r.json():
            logger.warning("no parent for %s: HTTP %s", full_name, r.status_code)
            return None
        return _repo(r.json()["parent"])

    async def readme(self, full_name: str) -> str:
        """The README as text, or "" if there's none or it can't be fetched.

        One missing README shouldn't cost the whole digest.
        """
        try:
            r = await self._get(
                f"/repos/{full_name}/readme", accept="application/vnd.github.raw"
            )
        except httpx.TransportError as e:
            logger.warning("no README for %s: %s", full_name, e)
            return ""
        if r.status_code != 200:
            if r.status_code != 404:
                logger.warning("no README for %s: HTTP %s", full_name, r.status_code)
            return ""
        return r.text
