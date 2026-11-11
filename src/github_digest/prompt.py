"""The instructions and the input the model gets."""

from datetime import datetime

from github_digest.collect import RepoEntry, clean_readme, star_counts

SYSTEM_PROMPT = """\
You are writing a digest of GitHub repositories recently starred by people the \
reader follows. For each repo you get its description, metadata, an excerpt of \
its README, and who starred it.

Write themed prose under ### headings. Each theme is a short paragraph that \
says what ties its repos together, mentioning each repo as an inline markdown \
link [owner/name](url) with a few words on what it is and what's distinctive \
about it, and who starred it in parentheses.

Repos marked "co-starred: yes" were starred by more than one person the reader \
follows. Always include them in a themed section and say who starred them.

Some people star far more than others. Don't let any one person's stars make \
up more than about a third of the repos in the themed sections: pick their \
most interesting and leave the rest out.

Don't write an "Also starred" section or a catch-all list; one is added \
afterwards for every repo you don't mention. Be concise.\
"""

INTERESTS_GUIDANCE = """

The reader's interests:

{interests}

Lead with repos that match these interests, and where the connection isn't \
obvious add a brief note on why the reader might care. Leave out repos with a \
single starrer that don't match, except for 3–5 of the most interesting of \
them, which go in a final section headed "### Something different".\
"""

NO_INTERESTS_GUIDANCE = """

Cover every repo in a themed section.\
"""

# As in rss-digest: the prohibitions matter more than the permission.
HISTORY_GUIDANCE = """

The user prompt may include a <previous_digests> block holding recent digests. \
Use it ONLY to:
- avoid describing again a repo you already covered; if it has new starrers, \
say so in a clause ("now starred by B as well") instead of re-describing it
- keep a sense of variety between digests.

Do NOT reuse their headings, ordering, or phrasing. If nothing connects, \
ignore them entirely.\
"""


def full_system_prompt(
    system_prompt: str, interests: str | None, history: list[tuple[str, str]]
) -> str:
    """The system prompt plus whichever guidance this run's input calls for."""
    if interests:
        system_prompt += INTERESTS_GUIDANCE.format(interests=interests.strip())
    else:
        system_prompt += NO_INTERESTS_GUIDANCE
    if history:
        system_prompt += HISTORY_GUIDANCE
    return system_prompt


def _day(d: datetime) -> str:
    return d.astimezone().strftime("%Y-%m-%d")


def _entry_lines(entry: RepoEntry, readme_length: int, viewer: str) -> list[str]:
    r = entry.repo
    meta = [r.language] if r.language else []
    meta.append(f"★{r.stars:,}")
    if r.pushed_at:
        meta.append(f"last push {_day(r.pushed_at)}")
    if r.topics:
        meta.append(f"topics: {', '.join(r.topics)}")

    lines = [f"## {r.full_name}", f"url: {r.url}", " · ".join(meta)]
    if r.description:
        lines.append(f"description: {r.description}")

    def who(stars):
        ordered = sorted(stars, key=lambda s: s.starred_at)
        return ", ".join(f"{s.login} ({_day(s.starred_at)})" for s in ordered)

    lines.append(f"starred by: {who(entry.in_window)}")
    if entry.earlier:
        lines.append(f"also starred earlier by: {who(entry.earlier)}")
    if entry.costarred:
        lines.append("co-starred: yes")
    if r.owner == viewer:
        lines.append("your own repo")
    readme = clean_readme(r.readme)[:readme_length]
    if readme:
        # Tagged, so the README's own ## headings can't pass for the next entry
        lines += ["<readme>", readme, "</readme>"]
    return lines


def build_prompt(
    entries: list[RepoEntry],
    start: datetime,
    end: datetime,
    readme_length: int,
    viewer: str,
    history: list[tuple[str, str]],
) -> str:
    lines = []
    if history:
        # A tag rather than a heading, so the model doesn't copy it (rss-digest)
        lines.append("<previous_digests>")
        for date, text in history:
            lines.append(f'\n<digest date="{date}">\n{text.strip()}\n</digest>')
        lines.append("</previous_digests>\n")

    lines.append(
        f"{len(entries)} repos starred by people you follow between "
        f"{_day(start)} and {_day(end)}:"
    )
    counts = ", ".join(f"{who} {n}" for who, n in star_counts(entries).most_common())
    lines.append(f"Stars per person: {counts}")
    for entry in entries:
        lines.append("")
        lines += _entry_lines(entry, readme_length, viewer)
    return "\n".join(lines)
