"""Summarize what the people you follow on GitHub have starred, using an LLM.

By default a digest covers every star since the last run; --since overrides
that. Model is selected with --model; any litellm-supported model string works.

Settings come from the command line; only secrets (GITHUB_TOKEN, else the `gh`
login, and the LLM provider's API key) come from the environment, which can be
filled from a .env file in the current directory.
"""

import argparse
import asyncio
import logging
import re
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import httpx
import litellm
import openai
from dotenv import load_dotenv
from markdown import markdown

from github_digest.collect import (
    PROMPT_BUDGET,
    RepoEntry,
    build_entries,
    clean_readme,
    fit_readme_length,
    newest_seen,
)
from github_digest.github import (
    GitHubClient,
    NewRepo,
    RateLimitError,
    TokenError,
    get_token,
)
from github_digest.history import load_history
from github_digest.prompt import SYSTEM_PROMPT, build_prompt, full_system_prompt
from github_digest.window import (
    lookback_start,
    parse_since,
    read_marker,
    state_path,
    window_start,
    write_marker,
)

DEFAULT_MODEL = "anthropic/claude-sonnet-5"
DEFAULT_COSTAR_DAYS = 30
DEFAULT_HISTORY = 3
DEFAULT_README_LENGTH = 2000
DESCRIPTION_LENGTH = 100


def complete(
    model: str, system_prompt: str, user_prompt: str, api_base: str | None = None
) -> str:
    """Send one system + user prompt to the model and return its text."""
    response = litellm.completion(
        model=model,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        api_base=api_base,
    )
    # Not streaming, so always a ModelResponse; this narrows the declared union
    if not isinstance(response, litellm.ModelResponse):
        raise TypeError(f"unexpected response type: {type(response).__name__}")
    choice = response.choices[0]
    content = choice.message.content
    # Reasoning models can spend their whole output limit thinking and return
    # no text; writing that out would produce an empty digest.
    if not content or not content.strip():
        usage = getattr(response, "usage", None)
        tokens = getattr(usage, "completion_tokens", "unknown")
        raise RuntimeError(
            f"model returned no text (finish_reason={choice.finish_reason}, "
            f"completion_tokens={tokens})"
        )
    return content


def unmentioned(digest: str, entries: list[RepoEntry]) -> list[RepoEntry]:
    """Entries the digest never names, as a whole owner/name (or in its URL).

    Whole-name matching, so a mention of simonw/llm-anthropic doesn't count as
    one of simonw/llm.
    """

    def named(e: RepoEntry) -> bool:
        name = re.escape(e.repo.full_name)
        return (
            re.search(rf"(?<![\w.-]){name}(?![\w-]|\.\w)", digest, re.IGNORECASE)
            is not None
        )

    return [e for e in entries if not named(e)]


def also_starred(entries: list[RepoEntry]) -> str:
    """One line per repo the model left out, so no star is silently dropped."""
    if not entries:
        return ""
    lines = ["### Also starred", ""]
    for e in entries:
        r = e.repo
        about = r.description or r.language or ""
        if len(about) > DESCRIPTION_LENGTH:
            about = about[:DESCRIPTION_LENGTH] + "…"
        line = f"- [{r.full_name}]({r.url})"
        if about:
            line += f" — {about}"
        lines.append(f"{line} · {', '.join(e.starrers)}")
    return "\n".join(lines)


def new_repos(created: list[NewRepo]) -> str:
    """One line per repo the people you follow created, grouped by owner.

    Written by code, never the model, so every one is listed.
    """
    if not created:
        return ""
    lines = ["### New repos", ""]
    for c in sorted(created, key=lambda c: (c.repo.owner.lower(), c.created_at)):
        r = c.repo
        line = f"- [{r.full_name}]({r.url})"
        if c.parent:
            line += f" (fork of [{c.parent.full_name}]({c.parent.url}))"
        elif c.fork:
            line += " (fork)"
        about = r.description
        if len(about) > DESCRIPTION_LENGTH:
            about = about[:DESCRIPTION_LENGTH] + "…"
        if about:
            line += f" — {about}"
        lines.append(line)
    return "\n".join(lines)


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def header(
    start: datetime,
    end: datetime,
    entries: list[RepoEntry],
    created: list[NewRepo] | None = None,
) -> str:
    s, e = start.astimezone(), end.astimezone()
    stars = sum(len(x.in_window) for x in entries)
    people = len({st.login for x in entries for st in x.in_window})
    parts = [
        f"{s:%b} {s.day} → {e:%b} {e.day}",
        _plural(stars, "star", "stars"),
        _plural(len(entries), "repo", "repos"),
        _plural(people, "person", "people"),
    ]
    if created:
        parts.append(_plural(len(created), "new repo", "new repos"))
    stats = " · ".join(parts)
    return f"# GitHub Digest — {e:%Y-%m-%d}\n\n*{stats}*"


def to_html(md_text: str, title: str) -> str:
    body = markdown(md_text, extensions=["footnotes"])
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
  body {{ max-width: 800px; margin: 2em auto; padding: 0 1em; font-family: sans-serif; line-height: 1.6; overflow-wrap: break-word; }}
  a {{ color: #0066cc; }}
  h3 {{ margin-top: 1.5em; }}
</style>
</head>
<body>
{body}
</body>
</html>"""


def _free_path(stem: str, ext: str) -> Path:
    """The default output name, numbered if taken.

    The marker has already moved past an earlier run's stars, so overwriting
    its digest would lose them for good. An explicit --output is overwritten.
    """
    path = Path(f"{stem}.{ext}")
    n = 2
    while path.exists():
        path = Path(f"{stem}-{n}.{ext}")
        n += 1
    return path


def _since(value: str) -> datetime:
    try:
        return parse_since(value, datetime.now(UTC))
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from None


def _at_least(minimum: int):
    def check(value: str) -> int:
        n = int(value)
        if n < minimum:
            raise argparse.ArgumentTypeError(f"must be {minimum} or more")
        return n

    return check


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Summarize what the people you follow on GitHub have starred."
    )
    llm = parser.add_argument_group("LLM")
    llm.add_argument(
        "--model",
        default=DEFAULT_MODEL,
        help=f"LiteLLM model string (default: {DEFAULT_MODEL})",
    )
    llm.add_argument("--model-url", help="API base URL for the model provider")
    llm.add_argument("--prompt-file", type=Path, help="replace the built-in prompt")
    llm.add_argument(
        "--print-prompt",
        action="store_true",
        help="print the prompt that would be sent and exit",
    )

    window = parser.add_argument_group("window")
    window.add_argument(
        "--since",
        type=_since,
        help="cover stars since 3d, 36h or YYYY-MM-DD instead of since the last run",
    )
    window.add_argument(
        "--costar-days",
        type=_at_least(1),
        default=DEFAULT_COSTAR_DAYS,
        help="how far back other people's stars count towards co-starring "
        f"(default: {DEFAULT_COSTAR_DAYS})",
    )

    digest = parser.add_argument_group("digest")
    digest.add_argument("--interests", type=Path, help="plain-text interests file")
    digest.add_argument(
        "--archive-dir",
        type=Path,
        help="folder of past digests to read (never written)",
    )
    digest.add_argument(
        "--history",
        type=_at_least(0),
        help=f"past digests to send with --archive-dir (default: {DEFAULT_HISTORY})",
    )
    digest.add_argument(
        "--readme-length",
        type=_at_least(0),
        default=DEFAULT_README_LENGTH,
        help=f"characters of each README to send (default: {DEFAULT_README_LENGTH})",
    )
    digest.add_argument("--html", action="store_true", help="write HTML")
    digest.add_argument(
        "--output", type=Path, help="default: ./github-digest-YYYY-MM-DD.md"
    )
    digest.add_argument("--quiet", action="store_true", help="no progress messages")
    digest.add_argument(
        "--verbose", action="store_true", help="also print stars per person"
    )
    digest.add_argument("--log-file", type=Path, help="log warnings to this file")
    return parser


def validate(args: argparse.Namespace) -> str | None:
    """A usage error the parser can't catch on its own, or None."""
    if args.history and not args.archive_dir:
        return "--history needs --archive-dir DIR to read digests from"
    # An explicit --archive-dir asserts the directory exists; a typo there would
    # otherwise just silently produce no history.
    if args.archive_dir and not args.archive_dir.is_dir():
        return f"--archive-dir not a directory: {args.archive_dir}"
    return None


async def summarize(
    args: argparse.Namespace,
    client: GitHubClient,
    entries: list[RepoEntry],
    start: datetime,
    now: datetime,
    log: Callable[[str], None],
) -> str | None:
    """The model's themed digest of `entries`, or None if --print-prompt printed it."""
    readmes = await asyncio.gather(*(client.readme(e.repo.full_name) for e in entries))
    for entry, text in zip(entries, readmes, strict=True):
        entry.repo.readme = text
    readme_length = fit_readme_length(
        [len(clean_readme(e.repo.readme)) for e in entries],
        args.readme_length,
        PROMPT_BUDGET,
    )
    if readme_length < args.readme_length:
        log(f"READMEs shortened to {readme_length} characters to fit the prompt")

    if args.verbose:
        counts = {}
        for e in entries:
            for s in e.in_window:
                counts[s.login] = counts.get(s.login, 0) + 1
        for login, n in sorted(counts.items(), key=lambda kv: -kv[1]):
            print(f"{n:4}  {login}", file=sys.stderr)

    viewer = await client.viewer()
    history = []
    if args.archive_dir:
        count = DEFAULT_HISTORY if args.history is None else args.history
        history = load_history(
            args.archive_dir, count, now.astimezone().strftime("%Y-%m-%d")
        )
        log(f"Including {len(history)} previous digest(s) from {args.archive_dir}")

    interests = args.interests.read_text() if args.interests else None
    base_prompt = args.prompt_file.read_text() if args.prompt_file else SYSTEM_PROMPT
    system_prompt = full_system_prompt(base_prompt, interests, history)
    user_prompt = build_prompt(entries, start, now, readme_length, viewer, history)

    if args.print_prompt:
        print("=== SYSTEM PROMPT ===")
        print(system_prompt)
        print("\n=== USER PROMPT ===")
        print(user_prompt)
        return None

    log(f"Summarizing {len(entries)} repos with {args.model}...")
    try:
        return complete(args.model, system_prompt, user_prompt, args.model_url)
    # litellm raises openai's exception classes; BudgetExceededError is its own.
    # RuntimeError and TypeError are complete() rejecting what came back.
    except (
        openai.OpenAIError,
        litellm.BudgetExceededError,
        RuntimeError,
        TypeError,
    ) as e:
        msg = str(e).lower()
        if any(
            w in msg for w in ("credit", "billing", "quota", "insufficient", "payment")
        ):
            print(
                "error: out of API credits — check your account with the "
                f"provider for {args.model}: {e}",
                file=sys.stderr,
            )
        else:
            print(f"error: LLM call failed: {e}", file=sys.stderr)
        sys.exit(1)


async def run(
    args: argparse.Namespace, client: GitHubClient, now: datetime, state_file: Path
) -> None:
    def log(msg: str) -> None:
        if not args.quiet:
            print(msg, file=sys.stderr)

    start = window_start(args.since, read_marker(state_file), now)
    lookback = lookback_start(start, now, args.costar_days)

    logins = await client.following()
    log(
        f"Fetching stars and new repos from {len(logins)} people since {start.astimezone():%Y-%m-%d %H:%M}..."
    )
    starred, made = await asyncio.gather(
        asyncio.gather(*(client.starred_since(u, lookback) for u in logins)),
        asyncio.gather(*(client.created_since(u, start) for u in logins)),
    )
    entries = build_entries([s for r in starred for s in r], start)
    created = [c for r in made for c in r]
    if not entries and not created:
        log(f"No new stars or repos since {start.astimezone():%Y-%m-%d %H:%M}.")
        return

    digest = None
    if entries:
        digest = await summarize(args, client, entries, start, now, log)
        if digest is None:
            return
    elif args.print_prompt:
        log("No new stars, so there's no prompt to send.")
        return

    date = now.astimezone().strftime("%Y-%m-%d")
    title = f"GitHub Digest — {date}"
    parts = [header(start, now, entries, created)]
    if digest is not None:
        parts.append(digest.strip())
        rest = also_starred(unmentioned(digest, entries))
        if rest:
            parts.append(rest)
    section = new_repos(created)
    if section:
        parts.append(section)
    # Only when there's model output to credit
    if digest is not None:
        parts.append(f"---\n*Generated by `{args.model}`*")
    md_text = "\n\n".join(parts) + "\n"

    ext = "html" if args.html else "md"
    output = args.output or _free_path(f"github-digest-{date}", ext)
    output.write_text(to_html(md_text, title) if args.html else md_text)
    log(f"Written to {output}")

    # Only now: a failed run must not make the next one skip these stars
    if args.since is None:
        write_marker(state_file, newest_seen(entries, created))


def main_sync() -> None:
    # Before anything reads the environment. Variables already set win.
    load_dotenv()
    parser = build_parser()
    args = parser.parse_args()
    error = validate(args)
    if error:
        parser.error(error)

    if args.log_file:
        logging.basicConfig(
            filename=args.log_file,
            level=logging.WARNING,
            format="%(asctime)s %(name)s %(levelname)s %(message)s",
        )

    async def go(token: str) -> None:
        client = GitHubClient(token)
        try:
            await run(args, client, datetime.now(UTC), state_path())
        finally:
            await client.aclose()

    try:
        asyncio.run(go(get_token()))
    except (TokenError, RateLimitError) as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)
    except httpx.HTTPError as e:
        print(f"error: GitHub request failed, try again later: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main_sync()
