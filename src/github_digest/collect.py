"""Group stars into one entry per repo, and size README excerpts for the prompt."""

import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime

from github_digest.github import NewRepo, Repo, Star

# Characters of README text across all repos, roughly 100k tokens. A big window
# (a month is ~500 repos) would otherwise overflow most context windows.
PROMPT_BUDGET = 400_000

IMAGE = re.compile(
    r"\[!\[[^\]]*\]\([^)]*\)\]\([^)]*\)"  # linked image, the usual badge
    r"|!\[[^\]]*\]\([^)]*\)"  # bare image
    r"|<img\b[^>]*>",
    re.IGNORECASE,
)
TAG = re.compile(r"<[^>]+>")


@dataclass
class RepoEntry:
    repo: Repo
    in_window: list[Star]
    earlier: list[Star]

    @property
    def starrers(self) -> list[str]:
        """Everyone who starred it, in-window first, each in the order they starred."""
        ordered = sorted(self.in_window, key=lambda s: s.starred_at)
        ordered += sorted(self.earlier, key=lambda s: s.starred_at)
        return list(dict.fromkeys(s.login for s in ordered))

    @property
    def costarred(self) -> bool:
        return len(self.starrers) >= 2

    @property
    def newest(self) -> datetime:
        return max(s.starred_at for s in self.in_window)


def build_entries(stars: list[Star], start: datetime) -> list[RepoEntry]:
    """Entries for repos starred at least once since `start`.

    Stars before `start` only count towards co-starring. Co-starred repos come
    first because they're the strongest signal, then the most recently starred.
    """
    by_repo: dict[str, RepoEntry] = {}
    seen: set[tuple[str, str]] = set()
    for s in stars:
        if (s.login, s.repo.full_name) in seen:
            continue
        seen.add((s.login, s.repo.full_name))
        entry = by_repo.setdefault(s.repo.full_name, RepoEntry(s.repo, [], []))
        (entry.in_window if s.starred_at >= start else entry.earlier).append(s)
    entries = [e for e in by_repo.values() if e.in_window]
    entries.sort(key=lambda e: e.newest, reverse=True)
    entries.sort(key=lambda e: not e.costarred)  # stable, so newest-first holds
    return entries


def star_counts(entries: list[RepoEntry]) -> Counter[str]:
    return Counter(s.login for e in entries for s in e.in_window)


def newest_seen(entries: list[RepoEntry], created: list[NewRepo]) -> datetime:
    """The latest star or new repo, which the marker records.

    Recording only stars would let a repo created after the newest star appear
    in the next digest too.
    """
    return max([e.newest for e in entries] + [c.created_at for c in created])


def clean_readme(text: str) -> str:
    """Drop badge and image lines and HTML tags, which cost tokens and say little."""
    lines = []
    for line in text.splitlines():
        if IMAGE.search(line) and not TAG.sub("", IMAGE.sub("", line)).strip():
            continue
        lines.append(TAG.sub("", line))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def fit_readme_length(
    lengths: list[int], length: int, budget: int = PROMPT_BUDGET
) -> int:
    """The longest per-README cap, up to `length`, that keeps the total in budget."""
    lo, hi = 0, length
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if sum(min(n, mid) for n in lengths) <= budget:
            lo = mid
        else:
            hi = mid - 1
    return lo
