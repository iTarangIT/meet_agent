# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

MeetingOps Agent is a standalone Python service that polls Fireflies for completed meeting transcripts, extracts structured meeting intelligence (summary, decisions, blockers, action items), and posts one summary per meeting to Discord. It also serves Discord slash commands for querying runtime state. All state is **in-memory only** — there is no database, cache, or external task store, and restarting clears everything (this is intentional, not a TODO).

## Commands

This project uses `uv` (lockfile `uv.lock`, package layout `src/meetingops_agent`).

```bash
uv run meetingops-agent                          # run the bot (entrypoint: meetingops_agent.main:main)
uv run --extra dev pytest -q                      # run the full test suite
uv run --extra dev pytest tests/test_analyzer.py  # run one test file
uv run --extra dev pytest -q -k poll_once         # run tests matching an expression
uv run python -m compileall src tests             # syntax check (used as the lint gate)
```

Requires Python 3.11–3.13. `pytest` runs in `asyncio_mode = "auto"` and `pythonpath = ["src"]` (configured in `pyproject.toml`), so async tests need no `@pytest.mark.asyncio` decorator and imports use the bare `meetingops_agent.*` package path.

Configuration is loaded from `.env` via `Settings.from_env()` (see `.env.example`). `DISCORD_BOT_TOKEN` and `FIREFLIES_API_KEY` are required; the process raises at startup without them.

## Architecture

Data flows in one direction: **Fireflies → analyzer → runtime store → formatters → Discord.** Each module is a layer in that pipeline and is constructed once in `discord_bot.MeetingOpsBot.setup_hook`.

- **`config.py`** — `Settings` frozen dataclass built from env vars. The only place env parsing happens.
- **`models.py`** — frozen dataclasses `Transcript`, `ActionItem`, `MeetingAnalysis`. These are the contract passed between every layer. `MeetingAnalysis.to_structured_json()` is the canonical structured output shape (mirrors the LLM `requiredSchema`).
- **`fireflies.py`** — `FirefliesClient` wraps the Fireflies GraphQL API. `list_completed_transcripts` fetches lightweight metadata (no sentence arrays) to limit rate-limit pressure; `get_transcript` then fetches the full transcript only for unprocessed meetings. Rate limiting (HTTP 429 or GraphQL `too_many_requests`) raises `FirefliesRateLimitError` carrying a `retry_after` datetime. Fireflies field names/shapes vary, so parsing is defensive (multiple fallback keys, dict-or-list handling, ms-vs-s timestamp normalization).
- **`analyzer.py`** — `TranscriptAnalyzer` turns a `Transcript` into a `MeetingAnalysis`. **Two paths:** if `OPENAI_API_KEY` + a session are present it calls an OpenAI-compatible chat endpoint (`_analyze_with_llm`); otherwise (or if the LLM call throws) it falls back to deterministic regex heuristics (`_analyze_heuristically`). The fallback is deliberate — an LLM failure must never stop polling.
- **`orchestrator.py`** — `MeetingOpsOrchestrator.poll_once()` ties it together: list → skip already-processed IDs → fetch → analyze → store → notify. A failure on one transcript posts a `🚨 Transcript Processing Failed` message and continues to the next; it does not abort the poll.
- **`runtime.py`** — `RuntimeStore` holds all process state (processed IDs, analyses, transcripts, tasks) and answers queries (`latest`, `pending_tasks`, `search`).
- **`formatters.py`** — pure functions that render `MeetingAnalysis`/`ActionItem` into the exact Discord text format. `truncate_discord` enforces the message length cap.
- **`discord_bot.py`** — `MeetingOpsBot` (discord.py `commands.Bot`). Owns the `aiohttp` session, the `@tasks.loop` poller (`fireflies_poll`), and all slash command registration (`register_commands`). On rate-limit it widens the poll interval until `retry_after`; it de-dupes repeated sync-failure messages via `_last_sync_failure`.

### Core invariant: never invent data

The single most important behavioral rule, enforced in both analyzer paths: **only create an action item from an explicit commitment or direct assignment** — with a named owner, exact-transcript evidence, and confidence ≥ `CONFIDENCE_THRESHOLD` (0.85). Ideas, questions, brainstorming, complaints, general goals, missing/ambiguous owners, and speculative wording are all discarded. The LLM path additionally re-validates every returned item against the actual transcript text (`evidence_set`) and the `SPECULATIVE_MARKERS` regex before trusting it — the model is not trusted to self-police. When touching the analyzer, preserve these guards; tests assert the exact extracted tuples.

### Multilingual handling

Transcripts may be English, Hindi, or Hinglish (Roman Hindi). The heuristic path carries extensive regex tables in `analyzer.py` for Hinglish/Devanagari assignment phrasing (`karega`, `karna hai`, `main karunga`, etc.), due-date normalization (`kal`→Tomorrow, `somvar`→Monday, …), and owner alias canonicalization. The LLM system prompt encodes the same normalization rules. Output is always normalized to English.

## Conventions

- Every module starts with `from __future__ import annotations`; domain objects are frozen dataclasses. Follow this when adding modules.
- The package is async throughout; `_maybe_await` in the orchestrator lets `notify` be sync (tests) or async (the bot).
- Tests use hand-rolled fakes (e.g. `FakeFireflies`), not mocking libraries, and assert on exact output strings/tuples — when changing formatter or extraction output, update the corresponding assertions.
- Discord slash-command quirk: `/todos` cannot be both a top-level command and a subcommand group, so owner filtering is exposed as `/todos name:<name>` plus a separate `/todos-mine <name>`. Don't "fix" this into a subcommand group.
