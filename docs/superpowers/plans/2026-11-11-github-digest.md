# github-digest Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A CLI, `github-digest`, that collects what the people you follow on GitHub starred since your last run, reads each repo, and writes a themed prose digest shaped by an optional interests file.

**Architecture:** An async `httpx` GitHub client fetches followed users and their recent stars (the `star+json` starred list already carries repo metadata, so only READMEs need extra requests). Pure functions group stars into per-repo entries, compute co-stars and per-person counts, and size README excerpts to a prompt budget. One `litellm` call writes the themed sections. Code then appends an "Also starred" list of any repo the model didn't mention, so nothing is dropped.

**Tech Stack:** Python ≥3.12, uv + hatchling, httpx, litellm, markdown, python-dotenv; dev: pytest, pytest-asyncio, ruff, ty.

**Spec:** `docs/superpowers/specs/2026-11-11-github-digest-design.md`. Sibling project for idiom and copyable code: `~/Projects/rss-digest` (especially `src/rss_digest/digest.py`).

## Global Constraints

- `requires-python = ">=3.12"`; package `github_digest` under `src/`; console script `github-digest = "github_digest.digest:main_sync"`; MIT license; no defaults that assume Ed's account or model gateway.
- Dependencies: `httpx`, `litellm`, `markdown`, `python-dotenv`. Dev group: `pytest`, `pytest-asyncio`, `ruff`, `ty`. `asyncio_mode = "auto"`.
- No code imported from `rss-digest`; copying and adapting functions is fine.
- Secrets only from environment / `.env`: `GITHUB_TOKEN` (else `gh auth token`), and the LLM provider's key read by litellm.
- Defaults: `--model anthropic/claude-sonnet-5`, `--costar-days 30`, `--history 3`, `--readme-length 2000`, first run window 3 days, output `./github-digest-YYYY-MM-DD.md` (`.html` with `--html`).
- **Never write to `--archive-dir`.**
- State file: `$XDG_STATE_HOME/github-digest/state.json`, falling back to `~/.local/state/github-digest/state.json`. Updated only after the digest file is written, and never on runs with `--since` or `--print-prompt`.
- Co-star counting is done in code. The model never sees the full 30-day star list, only in-window repos annotated with their starrers.
- Never silence lints (no `# noqa`, no ruff/ty ignores) — fix or raise.

## Review Focus

1. A followed account that's been deleted or renamed (404 on its starred list) must be skipped, not crash the run. → Task 2 test `test_starred_since_404_returns_empty`.
2. Hitting GitHub's rate limit mid-run (429, or 403 with `x-ratelimit-remaining: 0`) should wait briefly and retry, or fail with a clear message naming the reset time — never a traceback. → Task 2 tests `test_retries_after_rate_limit`, `test_rate_limit_far_reset_raises`.
3. A window with no new stars writes no file, leaves the marker alone, and says so. → Task 5 test `test_run_no_stars_writes_nothing`.
4. If the LLM call fails, the marker must not move, or the next run skips those stars. → Task 5 test `test_run_llm_failure_keeps_marker`.
5. `--since` given as a bare date means local midnight of that date; a date in the future or an unparseable value is a usage error, not an empty digest. → Task 1 tests `test_parse_since_date_is_local_midnight`, `test_parse_since_rejects_future_and_garbage`.

---

### Task 1: Project scaffold, time window, and state file

**Files:**
- Create: `pyproject.toml`, `LICENSE` (MIT, Ed Summers 2026), `.gitignore` (`.venv/`, `__pycache__/`, `.superpowers/`, `.env`, `dist/`, `github-digest-*.md`, `github-digest-*.html`), `src/github_digest/__init__.py`, `src/github_digest/window.py`, `tests/__init__.py`, `tests/test_window.py`

**Interfaces:**
- Produces:
  - `parse_since(value: str, now: datetime) -> datetime`. Accepts `Nd`, `Nh` (positive ints) or `YYYY-MM-DD` (local midnight, returned tz-aware). Raises `ValueError` for garbage or a result later than `now`. `now` is tz-aware UTC.
  - `DEFAULT_FIRST_RUN = timedelta(days=3)`
  - `window_start(since: datetime | None, marker: datetime | None, now: datetime) -> datetime`: `since` wins, then `marker`, else `now - DEFAULT_FIRST_RUN`.
  - `lookback_start(start: datetime, now: datetime, costar_days: int) -> datetime`: `min(start, now - timedelta(days=costar_days))`.
  - `state_path() -> Path` (XDG rule from Global Constraints)
  - `read_marker(path: Path) -> datetime | None`: `None` if the file is missing or unreadable JSON. Format: `{"last_star": "<ISO 8601 UTC>"}`.
  - `write_marker(path: Path, when: datetime) -> None`: creates parent dirs; writes atomically (temp file + `os.replace`).

- [ ] **Step 1: `git init`, write `pyproject.toml`** modeled on `~/Projects/rss-digest/pyproject.toml` (name `github-digest`, version `0.0.1`, description "Summarize what the people you follow on GitHub have starred, using an LLM", the dependencies and script above, `[tool.hatch.build.targets.wheel] packages = ["src/github_digest"]`). Run `uv sync`. Expected: creates `.venv` and `uv.lock` without errors.

- [ ] **Step 2: Write the failing tests** in `tests/test_window.py`:

```python
NOW = datetime(2026, 11, 11, 14, 0, tzinfo=UTC)

def test_parse_since_durations():
    assert parse_since("3d", NOW) == NOW - timedelta(days=3)
    assert parse_since("36h", NOW) == NOW - timedelta(hours=36)

def test_parse_since_date_is_local_midnight():
    got = parse_since("2026-11-08", NOW)
    assert got == datetime(2026, 11, 8).astimezone()  # local midnight, tz-aware

@pytest.mark.parametrize("bad", ["", "3w", "-2d", "0d", "yesterday", "2026-13-01", "2026-12-01"])
def test_parse_since_rejects_future_and_garbage(bad):
    with pytest.raises(ValueError):
        parse_since(bad, NOW)

def test_window_start_precedence():
    since, marker = NOW - timedelta(days=1), NOW - timedelta(days=5)
    assert window_start(since, marker, NOW) == since
    assert window_start(None, marker, NOW) == marker
    assert window_start(None, None, NOW) == NOW - timedelta(days=3)

def test_lookback_start_never_after_window():
    assert lookback_start(NOW - timedelta(days=2), NOW, 30) == NOW - timedelta(days=30)
    assert lookback_start(NOW - timedelta(days=45), NOW, 30) == NOW - timedelta(days=45)

def test_marker_roundtrip(tmp_path):
    p = tmp_path / "nested" / "state.json"
    assert read_marker(p) is None
    write_marker(p, NOW)
    assert read_marker(p) == NOW

def test_read_marker_corrupt_is_none(tmp_path):
    p = tmp_path / "state.json"; p.write_text("{not json")
    assert read_marker(p) is None

def test_state_path_respects_xdg(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert state_path() == tmp_path / "github-digest" / "state.json"
    monkeypatch.delenv("XDG_STATE_HOME")
    assert state_path() == Path.home() / ".local/state/github-digest/state.json"
```

- [ ] **Step 3: Run** `uv run pytest tests/test_window.py -v`. Expected: FAIL (ImportError).
- [ ] **Step 4: Implement** `src/github_digest/window.py` per the Interfaces block.
- [ ] **Step 5: Run** `uv run pytest tests/test_window.py -v && uv run ruff check && uv run ruff format --check && uv run ty check`. Expected: all pass, no lint findings.
- [ ] **Step 6: Commit** `git add -A && git commit -m "Scaffold github-digest with time window and state file"`

---

### Task 2: GitHub client

**Files:**
- Create: `src/github_digest/github.py`, `tests/test_github.py`

**Interfaces:**
- Consumes: nothing from earlier tasks.
- Produces:
  - `@dataclass class Repo: full_name: str; url: str; description: str; language: str | None; topics: list[str]; stars: int; pushed_at: datetime | None; owner: str; readme: str = ""`
  - `@dataclass(frozen=True) class Star: login: str; starred_at: datetime; repo: Repo` (`repo` excluded from hash/eq via `field(compare=False)`)
  - `class TokenError(Exception)`, `class RateLimitError(Exception)` (message includes reset time in local `HH:MM`)
  - `get_token() -> str`: `GITHUB_TOKEN` if set, else stdout of `gh auth token`. Raises `TokenError("set GITHUB_TOKEN or run `gh auth login`")` if neither works (including `gh` not installed).
  - `class GitHubClient:` `__init__(self, token: str, transport: httpx.AsyncBaseTransport | None = None, concurrency: int = 8, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep)`; base URL `https://api.github.com`; headers `Authorization: Bearer`, `X-GitHub-Api-Version: 2022-11-28`. An `asyncio.Semaphore(concurrency)` guards every request.
    - `async def viewer(self) -> str` (login from `GET /user`)
    - `async def following(self) -> list[str]` (`GET /user/following`, `per_page=100`, follows `Link: rel="next"`)
    - `async def starred_since(self, login: str, since: datetime) -> list[Star]`: `GET /users/{login}/starred`, `Accept: application/vnd.github.star+json`, `sort=created`, `direction=desc`, `per_page=100`. Stops paginating once a page's last `starred_at` < `since`; returns only stars ≥ `since`. 404 → `[]`.
    - `async def readme(self, full_name: str) -> str`: `GET /repos/{full_name}/readme` with `Accept: application/vnd.github.raw`; 404 → `""`.
    - `async def aclose(self) -> None`
  - Retry rule (in a private `_get`): on 429, or 403 with `x-ratelimit-remaining: 0`, wait `retry-after` seconds if present, else until `x-ratelimit-reset`. If the wait is ≤ 60s, `await sleep(wait)` and retry (at most 3 attempts). Otherwise raise `RateLimitError`. A 401 raises `TokenError("GitHub rejected the token")`. Any other error status → `raise_for_status()`.

- [ ] **Step 1: Write the failing tests** using `httpx.MockTransport` with a handler that routes on `request.url.path` and params. Build a `star_item(login_repo, starred_at)` helper that returns a `star+json` item: `{"starred_at": ..., "repo": {"full_name", "html_url", "description", "language", "topics", "stargazers_count", "pushed_at", "owner": {"login"}}}`.

```python
async def test_following_paginates():            # two pages via Link header → ["a", "b", "c"]
async def test_starred_since_stops_at_cutoff():  # page 1 straddles the cutoff; assert page 2 never requested and only stars >= since returned
async def test_starred_since_parses_repo():      # Star.repo fields filled; description None → "", topics missing → []
async def test_starred_since_404_returns_empty():
async def test_readme_raw_and_404():             # sends Accept vnd.github.raw; 404 → ""
async def test_retries_after_rate_limit():       # first response 429 retry-after: 2, then 200; assert sleep called with 2.0 and result returned
async def test_rate_limit_far_reset_raises():    # 403, x-ratelimit-remaining 0, reset in 1 hour → RateLimitError
async def test_unauthorized_raises_token_error():
def test_get_token_prefers_env(monkeypatch):     # GITHUB_TOKEN=abc → "abc", subprocess not called
def test_get_token_no_gh(monkeypatch):           # no env, subprocess.run raises FileNotFoundError → TokenError
```

Each test asserts the concrete values named in its comment. Pass a recording `async def fake_sleep(s)` as `sleep`.

- [ ] **Step 2: Run** `uv run pytest tests/test_github.py -v`. Expected: FAIL (ImportError).
- [ ] **Step 3: Implement** `src/github_digest/github.py` per the Interfaces block. Parse timestamps with `datetime.fromisoformat` (it accepts `Z` on 3.12).
- [ ] **Step 4: Run** `uv run pytest -v && uv run ruff check && uv run ty check`. Expected: all pass.
- [ ] **Step 5: Commit** `git commit -am "Add GitHub client for follows, stars and READMEs"` (add new files first).

---

### Task 3: Grouping stars into repo entries

**Files:**
- Create: `src/github_digest/collect.py`, `tests/test_collect.py`

**Interfaces:**
- Consumes: `Star`, `Repo` (Task 2).
- Produces:
  - `@dataclass class RepoEntry: repo: Repo; in_window: list[Star]; earlier: list[Star]` with properties `starrers -> list[str]` (distinct logins, in-window first, in order of starring) and `costarred -> bool` (`len(starrers) >= 2`), and `newest -> datetime` (latest in-window `starred_at`).
  - `build_entries(stars: list[Star], start: datetime) -> list[RepoEntry]`: groups by `repo.full_name`. Only repos with at least one in-window star (≥ `start`) are returned. Duplicate (login, repo) pairs are collapsed. Order: co-starred first, then by `newest` descending.
  - `star_counts(entries: list[RepoEntry]) -> Counter[str]` (in-window stars per login)
  - `newest_star(entries: list[RepoEntry]) -> datetime` (max of `newest`; this is what the marker stores)
  - `clean_readme(text: str) -> str`: removes lines that contain only images/badges (Markdown `![..](..)`, linked images `[![..](..)](..)`, or `<img>` tags), strips remaining HTML tags, and collapses 3+ newlines to 2.
  - `PROMPT_BUDGET = 400_000` (characters of README text, about 100k tokens)
  - `fit_readme_length(lengths: list[int], length: int, budget: int = PROMPT_BUDGET) -> int`: the largest `L ≤ length` with `sum(min(n, L) for n in lengths) ≤ budget`.

- [ ] **Step 1: Write the failing tests:**

```python
def test_build_entries_window_and_costar():
    # repo X: alice in window, bob 20 days earlier → one entry, costarred, starrers ["alice", "bob"]
    # repo Y: carol only before window → not returned
    # repo Z: dave in window → returned after X
def test_build_entries_dedupes_same_person():
def test_order_costarred_then_newest():
def test_star_counts_and_newest_star():
def test_clean_readme_drops_badges():
    text = "[![CI](https://x/b.svg)](https://x)\n![logo](l.png)\n<img src=a.png>\n# Title\n\n\n\nSome <b>bold</b> text"
    assert clean_readme(text) == "# Title\n\nSome bold text"
def test_fit_readme_length():
    assert fit_readme_length([100, 100], 2000, budget=1000) == 2000
    assert fit_readme_length([3000, 3000, 10], 2000, budget=2010) == 1000
    assert fit_readme_length([5000] * 4, 2000, budget=0) == 0
```

- [ ] **Step 2: Run** `uv run pytest tests/test_collect.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** `src/github_digest/collect.py`. `fit_readme_length` is a binary search over `0..length`.
- [ ] **Step 4: Run** `uv run pytest -v && uv run ruff check && uv run ty check`. Expected: pass.
- [ ] **Step 5: Commit** `"Group stars into repo entries with co-stars"`

---

### Task 4: Prompt and history

**Files:**
- Create: `src/github_digest/prompt.py`, `src/github_digest/history.py`, `tests/test_prompt.py`, `tests/test_history.py`

**Interfaces:**
- Consumes: `RepoEntry` (Task 3).
- Produces:
  - `history.py`: `load_history(archive_dir: Path, count: int, today: str) -> list[tuple[str, str]]` and `digest_to_text(raw: str) -> str`, copied from `~/Projects/rss-digest/src/rss_digest/digest.py` together with `digest_date`, `DATE_IN_NAME` and `NOISE_LINE`. `NOISE_LINE` is adapted to match this tool's header lines (`GitHub Digest …`, the stats line from Task 5's `header()`, `Generated by …`, `---`).
  - `prompt.py`:
    - `SYSTEM_PROMPT`: must instruct the model to write themed prose under `###` headings in the style of rss-digest (each theme is a paragraph with repos as inline Markdown links `[owner/name](url)` and who starred them); to put co-starred repos (marked in the input) in a themed section and say who starred them; to keep any one person's stars from making up more than about a third of the themed repos (pick that person's most interesting and leave the rest out); to not write an "Also starred" section (code adds it); and to be concise.
    - `INTERESTS_GUIDANCE`: a format string with `{interests}`. It says: lead with repos matching these interests, add a brief "why you might care" where the connection isn't obvious, omit single-starrer repos that don't match unless they're among 3–5 picks for a final `### Something different` section.
    - `NO_INTERESTS_GUIDANCE`: cover every repo in themed sections; no "Something different" section.
    - `HISTORY_GUIDANCE`: adapted from rss-digest's. Use `<previous_digests>` only to avoid re-describing repos already covered; if a covered repo has new starrers, say so in a clause ("now starred by B as well"). Don't reuse headings or phrasing.
    - `full_system_prompt(system_prompt: str, interests: str | None, history: list[tuple[str, str]]) -> str`
    - `build_prompt(entries: list[RepoEntry], start: datetime, end: datetime, readme_length: int, viewer: str, history: list[tuple[str, str]]) -> str`. History goes in `<previous_digests>` first (format as rss-digest's `build_prompt`). Then a line `N repos starred by people you follow between <start> and <end>:`, a "Stars per person" line listing the counts from `star_counts` in descending order, and one block per entry:

```
## owner/name
url: https://github.com/owner/name
Python · ★1,846 · last push 2026-11-01 · topics: fonts, typography
description: …
starred by: alice (2026-11-10), bob (2026-11-09)
also starred earlier by: carol (2026-10-20)      ← only if entry.earlier
co-starred: yes                                  ← only if entry.costarred
your own repo                                    ← only if repo.owner == viewer
readme:
<clean_readme(readme)[:readme_length]>           ← omitted when empty or readme_length == 0
```

- [ ] **Step 1: Write the failing tests:**

```python
def test_full_system_prompt_variants():  # interests text appears in output; NO_INTERESTS_GUIDANCE used when None; HISTORY_GUIDANCE only when history non-empty
def test_build_prompt_entry_block():     # asserts the exact lines above for an entry with earlier stars, costar, own repo, README truncated to readme_length
def test_build_prompt_omits_readme_when_zero():
def test_build_prompt_history_block():   # "<previous_digests>" precedes the repo list and contains '<digest date="2026-11-08">'
def test_star_counts_line_sorted():
# test_history.py: port rss-digest's tests/test_history.py cases for load_history/digest_to_text (skip today, .md and .html, count limit, missing dir), adjusted to this tool's header text
```

- [ ] **Step 2: Run** `uv run pytest tests/test_prompt.py tests/test_history.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** `history.py` and `prompt.py`.
- [ ] **Step 4: Run** `uv run pytest -v && uv run ruff check && uv run ty check`. Expected: pass.
- [ ] **Step 5: Commit** `"Add prompt building and digest history"`

---

### Task 5: CLI, digest assembly, and README

**Files:**
- Create: `src/github_digest/digest.py`, `tests/test_digest.py`, `README.md`

**Interfaces:**
- Consumes: everything above.
- Produces:
  - `complete(model: str, system_prompt: str, user_prompt: str, api_base: str | None = None) -> str`: copied from rss-digest, including the empty-content check.
  - `unmentioned(digest: str, entries: list[RepoEntry]) -> list[RepoEntry]`: entries whose `full_name` (case-insensitive) or `url` doesn't appear in `digest`.
  - `also_starred(entries: list[RepoEntry]) -> str`: `""` if empty. Otherwise `### Also starred` followed by one bullet per entry: `- [owner/name](url) — <description truncated to 100 chars, or language if no description> · <starrers joined with ", ">`.
  - `header(start: datetime, end: datetime, entries: list[RepoEntry]) -> str`: `# GitHub Digest — YYYY-MM-DD` (end date, local), a blank line, then `*Nov 8 → Nov 11 · S stars · R repos · P people*`. S = in-window stars, R = entries, P = distinct in-window starrers.
  - `to_html(md_text: str, title: str) -> str`: copied from rss-digest.
  - `build_parser() -> argparse.ArgumentParser`. Groups: **LLM** (`--model`, `--model-url`, `--prompt-file`, `--print-prompt`); **window** (`--since`, parsed with `parse_since` and turned into `argparse.ArgumentTypeError` on `ValueError`; `--costar-days` positive int, default 30); **digest** (`--interests FILE`, `--archive-dir DIR`, `--history N`, `--readme-length N` ≥ 0, `--html`, `--output PATH`, `--quiet`, `--verbose`, `--log-file FILE`). `--history` without `--archive-dir`, or a missing `--archive-dir`, is an error, as in rss-digest.
  - `async def run(args: argparse.Namespace, client: GitHubClient, now: datetime, state_file: Path) -> None`: the pipeline below. Tests drive it directly.
  - `main_sync() -> None`: `load_dotenv()`, parse args, `get_token()` (print the `TokenError` message and exit 1), build the client, `asyncio.run(run(...))` with `now = datetime.now(UTC)` and `state_path()`. `RateLimitError` → message and exit 1.

  Pipeline in `run`: compute `start = window_start(args.since, read_marker(state_file), now)` and `lookback = lookback_start(start, now, args.costar_days)`. Fetch `viewer()` and `following()`. Gather `starred_since(login, lookback)` for every login concurrently. Call `build_entries`. If there are no entries, log "No new stars since <start>." and return, writing nothing. Fetch READMEs for the entries concurrently into `repo.readme`. Compute `fit_readme_length` over the cleaned README lengths; if it's below `args.readme_length`, log that READMEs were shortened to fit. Load history if requested, read the interests file if given, and either print the prompts (`--print-prompt`) or call `complete`. Assemble `header + digest + also_starred(unmentioned(...)) + footnote` (footnote ``*Generated by `<model>`*`` as in rss-digest), render HTML if asked, and write the output. Only then, if `args.since is None`, call `write_marker(state_file, newest_star(entries))`. `--verbose` prints the per-person star counts to stderr. LLM errors are handled as in rss-digest's `main` (credit/billing message, otherwise "LLM call failed") and exit 1 *before* the marker is written.

- [ ] **Step 1: Write the failing tests.** Use a `MockTransport`-backed `GitHubClient` fixture with two followed users and a handful of stars, and patch `github_digest.digest.complete` to return canned Markdown that links one of the repos.

```python
def test_unmentioned_case_insensitive():
def test_also_starred_format():
def test_header_counts():
def test_parser_rejects_bad_since():   # build_parser().parse_args(["--since", "nope"]) → SystemExit
async def test_run_writes_digest_and_marker(tmp_path):
    # output has header, canned digest text, "### Also starred" listing only the repos the canned text didn't link, footnote;
    # read_marker(state_file) == newest in-window starred_at
async def test_run_since_does_not_move_marker(tmp_path):
async def test_run_no_stars_writes_nothing(tmp_path):     # no output file; marker unchanged
async def test_run_llm_failure_keeps_marker(tmp_path):    # complete raises → SystemExit(1); no output; marker unchanged
async def test_run_print_prompt_writes_nothing(tmp_path, capsys):  # stdout has "=== SYSTEM PROMPT ==="; no file; marker unchanged
async def test_run_html_output(tmp_path):                 # --html → file starts with "<!DOCTYPE html>"
```

- [ ] **Step 2: Run** `uv run pytest tests/test_digest.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** `src/github_digest/digest.py`.
- [ ] **Step 4: Run** `uv run pytest -v && uv run ruff check && uv run ruff format --check && uv run ty check`. Expected: all pass.
- [ ] **Step 5: Smoke test against real GitHub without the LLM:** `uv run github-digest --since 1d --print-prompt | head -60`. Expected: a prompt listing roughly 10 repos with starrers, and no state file created (`ls ~/.local/state/github-digest/` is empty or missing).
- [ ] **Step 6: Write `README.md`.** Cover what it does, install (`uv tool install`), quick start, a flags table grouped like rss-digest's, how the time window and marker work, the co-star lookback, `--interests` (including that `rss-digest-interests` output works as-is), and `--archive-dir` (read-only). Keep it short; polish can come later.
- [ ] **Step 7: Commit** `"Add github-digest CLI and README"`
