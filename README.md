# github-digest

Summarizes what the people you follow on GitHub have starred, using your choice
of LLM. Instead of catching the odd "X starred Y" in your home feed, you get one
readable page: the repos grouped by theme, what each one is, who starred it, and
which ones several people found at once.

A sibling of [rss-digest](https://github.com/edsu/rss-digest).

## Example

An excerpt from a real daily digest:

> *Dec 20 → Dec 21 · 17 stars · 16 repos · 9 people · 6 new repos*
>
> ### Reproducible work with receipts
>
> Three tools that make a working artifact verifiable after the fact.
> [marimo-team/marimo](https://github.com/marimo-team/marimo) is a reactive
> Python notebook stored as pure Python, with SQL, deterministic execution,
> script and app deployment and AI pairing (davidmcclure).
> [claudioc/clipotle](https://github.com/claudioc/clipotle) turns directories of
> photos and short clips into reproducible MP4 montages from a versionable YAML
> manifest and FFmpeg (co-starred by filippog and atomotic).
> [writerslogic/c2pa-warc](https://github.com/writerslogic/c2pa-warc) is a
> zero-dependency Rust crate, also built for wasm and Python, that stores C2PA
> manifest stores as a dedicated final record in WARC 1.1 web archives
> (atomotic).
>
> ### New repos
>
> - [csev/ihts-media](https://github.com/csev/ihts-media) — The Media Files for IHTS
> - [EdwardBetts/exif-parser](https://github.com/EdwardBetts/exif-parser) (fork of
>   [bwindels/exif-parser](https://github.com/bwindels/exif-parser)) — A
>   javascript library to extract EXIF metadata from JPEG images, in node and in
>   the browser.

## What you need

- A GitHub login: either `gh auth login` or a `GITHUB_TOKEN` in the environment
- An API key for an AI service (anything [LiteLLM](https://docs.litellm.ai/)
  supports, or a local model)
- [uv](https://docs.astral.sh/uv/)

## Install

```bash
uv tool install git+https://github.com/edsu/github-digest
```

## Quick start

```bash
export ANTHROPIC_API_KEY=sk-ant-...
github-digest
```

The digest is written to `github-digest-YYYY-MM-DD.md` in the current
directory (`-2`, `-3`… if you run it more than once a day, so an earlier digest
is never overwritten). Pass `--html` for HTML.

Secrets can also go in a `.env` file in the directory you run it from.
Variables already set in the environment take precedence.

## Other providers

`--model` takes a [LiteLLM model string](https://docs.litellm.ai/docs/providers),
and its prefix decides which API key is read: `anthropic/...` reads
`ANTHROPIC_API_KEY`, `gemini/...` reads `GEMINI_API_KEY`, and so on.

For any OpenAI-compatible endpoint (a hosted gateway, vLLM, LM Studio and the
like), use the `openai/` prefix and point `--model-url` at the endpoint. The key
goes in `OPENAI_API_KEY` even though it isn't an OpenAI key:

```bash
export OPENAI_API_KEY=your-gateway-key
github-digest --model openai/some-model --model-url https://gateway.example.com/v1
```

LiteLLM removes the `openai/` prefix before sending the request, so the endpoint
receives `some-model` as the model name.

## How the time window works

By default each run covers every star and new repo since the newest one the
last run covered, so you can run it daily, weekly or whenever you like and nothing is
skipped or repeated. The first run covers the last 3 days. The marker lives in
`$XDG_STATE_HOME/github-digest/state.json` (default
`~/.local/state/github-digest/state.json`) and only moves once a digest has been
written.

`--since 3d`, `--since 36h` or `--since 2026-11-08` covers a window of your
choosing instead, and leaves the marker alone.

## Co-stars

A repo starred by two or more people you follow is a stronger signal than one
person's star, so it always appears and the digest says who starred it. Stars
from the last 30 days count towards this even if they fall before the window
(`--costar-days N` to change it). The counting happens in code; the model only
sees the repos in your window.

## Interests

`--interests FILE` points at a plain-text or Markdown file describing what you
care about, e.g.:

```markdown
- web archiving, digital preservation, WARC tools
- digital libraries, metadata, linked data
- Python command-line tools, local-first software
```

With it, matching repos come first, with a note on why they're relevant, plus a
short "Something different" section of surprises. Without it, every repo goes
into a themed section. The output of `rss-digest-interests` works as-is, so one
file can serve both tools.

Whatever the model doesn't mention is listed under "Also starred", one line
each, so no star is silently dropped.

## New repos

The digest ends with a list of every public repo the people you follow created
in the window, forks and all, one line each. It's written in code, not by the
model, so nothing is left out. A run with new repos but no new stars still
writes a digest, without calling the model.

## History

`--archive-dir DIR` sends your last few digests (`--history N`, default 3) along
with the new stars, so a repo you've already read about isn't described again
(the digest notes "now starred by B as well" instead). **Nothing is ever written
to `--archive-dir`**: you file the digests you want to keep there yourself.

## Options

| Option | Default |
|--------|---------|
| `--model MODEL` | `anthropic/claude-sonnet-5` |
| `--model-url URL` | the provider's endpoint |
| `--prompt-file FILE` | built-in prompt |
| `--print-prompt` | off (print the prompt and exit, no LLM call) |
| `--since WHEN` | since the last run |
| `--costar-days N` | `30` |
| `--interests FILE` | none |
| `--archive-dir DIR` | none |
| `--history N` | `3` |
| `--readme-length N` | `2000` characters of each README |
| `--html` | off |
| `--output PATH` | `./github-digest-YYYY-MM-DD.md` |
| `--quiet` / `--verbose` / `--log-file FILE` | off |

If a large window would make the prompt too big, README excerpts are shortened
to fit and the tool says so.

## Development

```bash
uv sync
uv run pytest
uv run ruff check && uv run ruff format --check src tests && uv run ty check
```
