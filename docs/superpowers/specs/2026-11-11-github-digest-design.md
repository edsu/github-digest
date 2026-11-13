# github-digest — design

*2026-11-11*

## Why

Ed follows 369 people on GitHub. Some of them find interesting things, and the
GitHub home feed occasionally shows it ("X starred Y"), but the feed is mostly
issues and pull requests, holds only the last 300 events (13 stars when we
looked), and nothing connects one discovery to another.

`github-digest` gathers what the people you follow have starred since you last
looked, reads each repo, and writes a readable digest grouped by theme, with
your own interests shaping what comes first and how it's framed. It is a
sibling of [`rss-digest`](https://github.com/edsu/rss-digest) and should feel
like it: same kind of tool, same kind of output.

Success: every few days Ed runs it, reads one page, and finds a few repos worth
a closer look, without wading through a feed.

## Measured volume (2026-11-11)

From Ed's account, using each followed user's starred list with timestamps:

| Window | Stars | Distinct repos | People |
|--------|-------|----------------|--------|
| 1 day  | 12    | 10             | 9      |
| 7 days | 130   | 122            | 41     |
| 30 days| 552   | 519            | 98     |

One person (`cheeaun`) made 33 of the week's 130 stars. Repos starred by more
than one person are rare (a handful a week) and therefore a meaningful signal.
Fetching the first page of stars for all 369 people used well under 10% of the
hourly API limit.

## Goals

- Collect stars made by people you follow within a time window.
- Look at each starred repo: description, README, topics, language, star count,
  recent activity.
- Write a prose digest grouped by theme, in the style of `rss-digest`'s output
  (see `~/Projects/rss-digest/example.md`): a heading per theme, a paragraph
  that ties the theme together with repos linked inline, and who starred each.
- Let a plain-text interests file shape ordering and framing.
- Run on any cadence: by default, everything since the last run.

## Non-goals (for now)

- **People's own commits and releases.** Ed expects them to be too noisy. They
  may come back later. (New repos were added on 2026-11-12; see "New repos"
  below.)
- **Drafting the interests file automatically.** A later command,
  `github-digest interests`, could draft one from Ed's own non-fork repos (55
  updated since 2023, mostly Python, then JS/HTML/TypeScript). It's deferred
  until a few real digests show what the file should contain.
- **Bookmarks as an interest source.** Bookmarks reflect reading more than
  building; that idea belongs with `rss-digest` or a separate tool. If both tools
  read the same plain-text interests file, one file can serve both.
- **Your own stars as an interest source.** Ed rarely stars things.
- **Browser history.** Too noisy and too personal.

## Anti-goals

- A firehose: a long undifferentiated list is a failure even if it's accurate.
- One heavy starrer drowning out everyone else.
- Re-describing from scratch a repo already covered in a recent digest.
- Writing into the archive folder (it's curated by hand; see below).
- Being tied to any particular bookmark manager or other external service
  besides GitHub and the LLM.

## What the digest contains

Header: date range covered, and counts ("58 stars · 52 repos · 23 people"),
plus "· 12 new repos" when there are any.

Then, in order:

1. **Themed sections.** Repos that match your interests, grouped into themes.
   Each theme is a heading plus a prose paragraph with repos linked inline, who
   starred each, and where relevant a short note on why it connects to your
   interests.
2. **Repos starred by two or more people you follow always appear** in a themed
   section, whether or not they match your interests, and the prose says who
   starred them. A repo in the window counts as co-starred if at least one
   *other* person you follow starred it within the co-star lookback (default 30
   days, `--costar-days N`), even if their star falls before the window.
   (Ed's decision.)
3. **Something different.** Three to five off-interest repos the model judges
   most interesting, so there's room for surprise.
4. **Also starred.** Every remaining repo (off-interest, one starrer), one line
   each: name linked, a few words on what it is, who starred it. Nothing is
   silently dropped.

5. **New repos.** Every public repo created in the window by an account you
   follow (see "New repos" below), one line each.

Without an interests file, there's no relevance split: every repo goes into
themed sections, co-starred repos are still called out, and sections 3 and 4
are omitted. *(My call.)*

If the archive shows a repo was covered in a previous digest and someone new
has starred it since, the digest says so briefly ("now starred by B as well")
instead of describing it again.

Output is Markdown by default; `--html` renders HTML, as in `rss-digest`.

## How it's built (decided)

Modeled on `rss-digest` (`~/Projects/rss-digest`). These are Claude's calls,
which Ed accepted:

- Standalone Python ≥3.12 CLI, packaged with `uv`/hatchling, its own repo; no
  code shared with `rss-digest`.
- `httpx` for GitHub, `litellm` for the model (so any provider works, including
  the OpenAI-compatible gateway Ed uses with `--model-url`), `markdown` for HTML.
- Settings as command-line flags; secrets from the environment or a `.env` file.
- Dev tooling as in `rss-digest`: `pytest`, `pytest-asyncio`, `ruff`, `ty`.
- Name: `github-digest`, command `github-digest`. (The working folder is
  `github-summary`; that's just the folder.)
- **Set up so it can go on PyPI** (package metadata, MIT license, entry point,
  no defaults that assume Ed's account or gateway), but polish such as a full
  README, CI matrix and release workflow can wait. (Ed's decision.)

### GitHub access

- Token from `GITHUB_TOKEN` if set, otherwise `gh auth token`.
- Followed accounts: `GET /user/following` (paginated).
- Stars with timestamps: `GET /users/{login}/starred` with
  `Accept: application/vnd.github.star+json`, `sort=created`, paginating only
  until stars are older than the window start or the co-star lookback,
  whichever is earlier. Most people fit 30 days in one page, so this costs about
  the same as a short window.
- **Co-star counting happens in code, fresh each run, with no cache or data
  file.** The model never sees the 30-day star list; it gets only the repos in
  the window, each annotated with who starred it and when (in-window and
  lookback stars marked separately).
- Repo detail: repo metadata plus README (`GET /repos/{owner}/{repo}/readme`).
  Fetch each distinct repo once, even if several people starred it.
- New repos: `GET /users/{login}/repos` with `sort=created`, paginating only
  until repos are older than the window start. Each fork gets one
  `GET /repos/{owner}/{repo}` for its parent.
- Do not use the home feed / received events API: it's capped and mostly noise.

### Time window

- **Default: since the last run.** The tool records the timestamp of the newest
  star or new repo it covered in a state file under `~/.local/state/github-digest/` (or the
  platform equivalent). It's updated only after a digest is written
  successfully.
- **First run** (no state): last 3 days. *(My call.)*
- **`--since`** takes a duration (`3d`, `36h`) or a date (`2026-11-08`) and
  overrides the state file. Runs with `--since` do not move the marker, so an
  ad-hoc look back doesn't make the next regular run skip anything. *(My call.)*

### Interests

- `--interests FILE`: optional plain-text (or Markdown) file written by hand,
  e.g. "web archiving, digital libraries, Python tooling, local-first software…".
  Passed to the model as-is. The model decides which repos match.
- `rss-digest` already ships `rss-digest-interests`, which drafts a short
  Markdown bullet list of interests from a bookmarks export. That output should
  work unchanged as an `--interests` file, so one file can serve both tools.

### History (archive)

- `--archive-dir DIR`, `--history N` (default 3), same semantics as
  `rss-digest`: the last N digests you filed there are sent with the new data so
  the model can avoid repeating itself and note new stars on old repos.
- **Nothing is ever written to `--archive-dir`.** You file digests there
  yourself.
- The New repos section of a past digest is left out of what's sent, since new
  repos never go to the model.

### New repos

Added 2026-11-12. In a 30-day sample of Ed's 369 follows there were 243 new
public repos (125 not forks, 87 of those non-empty with a description), so
about 55 a week. Ed's decisions:

- **List them all, unfiltered:** forks, empty repos and repos without a
  description included, no per-person cap, no LLM curation. Filtering can be
  added later if real digests show it's needed.
- **Same window as the stars.**
- **A plain list written by code**, in its own section after "Also starred".
  New repos never go to the model and aren't mentioned in the themed prose.
- **A new repo that is also starred appears in both places.**

Claude's calls:

- Grouped by owner (alphabetical, case-insensitive), oldest first within each
  owner. Each line is the linked name, "(fork of [parent](url))" for forks (or
  "(fork)" if the parent can't be fetched), and the description truncated like
  "Also starred".
- A run with new repos but no stars still writes a digest, with no model call
  and no "Generated by" footer. `--print-prompt` then just says there's no
  prompt to send.
- Only repos the account owns: repos people create inside organizations they
  belong to are missed, unless you follow the organization.
- Known gap: a repo created private and later made public keeps its original
  `created_at`, so it's missed.

### Model

- `--model` (default as in `rss-digest`), `--model-url`, `--prompt-file`,
  `--print-prompt` (print the full prompt and exit).
- Repo data the code can compute is computed in code and handed to the model,
  not left for it to infer: who starred each repo, the co-starred list, and
  per-person star counts.
- `--readme-length N` caps how much of each README is sent (counterpart of
  `rss-digest`'s `--summary-length`). Default 2000 characters. *(My call.)*

### Other flags

`--html`, `--output PATH` (default `./github-digest-YYYY-MM-DD.md`), `--quiet`,
`--verbose`, `--log-file`, mirroring `rss-digest`.

## Left to the builder

- How to keep one heavy starrer from dominating (prompt guidance, capping their
  share of the themed sections, or both), as long as the anti-goal holds.
- Concurrency and backoff for GitHub requests, including secondary rate limits.
- Whether the model call is a single request or split when a large window
  (e.g. 30 days, ~500 repos) would exceed the context window; a large window
  should either work or fail clearly with a suggestion, never truncate silently.
- Whether to skip repos the user owns or has already starred (sensible to at
  least mark them).
- Exact prompt wording, the HTML template, and test structure.
