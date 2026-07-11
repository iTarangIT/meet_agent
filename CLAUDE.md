# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

MeetingOps Agent is a standalone Python service that polls Fireflies for completed meeting transcripts, extracts a complete per-person work-list from each one, and posts it to Discord — grouped owner → project. It also runs a **daily 9:30 IST post** of the action items from every meeting held since the previous post, and serves slash commands for querying and managing tasks.

State is persisted in SQLite (`DATABASE_PATH`, default `./data/meetingops.db`): processed meetings, analyses, transcripts, a unified `tasks` table (manual + meeting-extracted), and a `meta` key-value table holding the digest watermark. `RuntimeStore` also works store-less (tests pass no store), so every task path has a memory-only mirror.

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
- **`runtime.py`** — `RuntimeStore` holds process state and is the single entry point to the task table (`open_tasks`, `add_manual_task`, `complete_task`, `meetings_since_digest`). `_rows_for_analysis` turns a `MeetingAnalysis` into idempotent task rows keyed on `(meeting_id, ordinal)` — `ordinal` is the index in the *full* `action_items` list, so re-analysis never re-identifies a task and a `done` task is never revived.
- **`dates.py`** — stdlib-only leaf module: `today_in_tz`, `time_in_tz`, `parse_base_date`, and `anchor_due` (turns a relative label like "Friday"/"kal" into an absolute ISO date against the meeting date). Used by manual tasks; meeting posts no longer render dates.
- **`formatters.py`** — pure functions rendering `MeetingAnalysis`/`Task` into Discord text. `format_meeting_messages` and `format_digest_messages` return **lists of messages**; `format_open_tasks` renders `/todos`.
- **`discord_bot.py`** — `MeetingOpsBot` (discord.py `commands.Bot`). Owns the `aiohttp` session, the `@tasks.loop` poller (`fireflies_poll`), and all slash command registration (`register_commands`). On rate-limit it widens the poll interval until `retry_after`; it de-dupes repeated sync-failure messages via `_last_sync_failure`.

### Core behaviour: completeness, with the owner as the guard

The two analyzer paths deliberately obey **different rules**, and this is the thing most likely to be "fixed" by mistake:

- **LLM path (`_analyze_with_llm` → `_analysis_from_parsed`) — interpret freely.** The team's meetings are rambling Hinglish standups where work is assigned in fragments and hedged wording ("maybe you can", "my idea is", "so please try"). A verbatim-evidence rule made the bot emit ~1 task for a 40-task meeting, so it was removed: LLM items are **not** gated on evidence, a `SPECULATIVE_MARKERS` regex, or a confidence score. The model is expected to rewrite, decompose one remark into several atomic bullets, and infer the owner from conversation flow. What remains enforced in code: a non-empty owner (canonicalized against `participants`/`discord_user_mapping` by `_resolve_owner`), a non-vacuous task, and no `(owner, task)` duplicates. Everything else is enforced by the system prompt.
- **Heuristic path (`_analyze_heuristically`) — stay strict.** It runs unsupervised when OpenAI is down, so it keeps the original guards: explicit assignment patterns only, `CONFIDENCE_THRESHOLD` (0.85), and `SPECULATIVE_MARKERS`. Do not relax these to "match" the LLM path.

`ActionItem.project` is the workstream ("IoT (Intellicar) Dashboard", "Infrastructure"); it drives the sub-headings under each owner. `None` means the item renders directly under the owner's name.

### Discord output is multi-message

A meeting post exceeds Discord's 2,000-char cap, so `format_meeting_messages(analysis, limit)` returns a **list**: a header, then one message per owner, split at a project boundary (heading repeated as `(cont.)`) if a single person overflows. `notify` is called once per message. Never collapse this back into one `truncate_discord`'d string — truncation silently drops people's tasks.

The meeting post carries **no due dates, no `[#id]`, no confidence, no summary/decisions** — action items only. `/todos` is the surface that shows ids and due dates.

### The 9:30 IST post

`daily_digest` (a `@tasks.loop(time=...)` with a tz-aware `datetime.time`) posts `format_digest_messages(store.meetings_since_digest())` to `settings.discord_channel_id` — *not* the mutable `notification_channel_id`. `meetings_since_digest()` reads the `last_digest_at` watermark from the `meta` table and returns every analysis stored after it (so an evening meeting's tasks land the next morning); with no watermark yet it returns only the latest meeting, so the first run after a deploy doesn't dump the backlog. `post_daily_digest` advances the watermark; `/digest` previews without advancing it.

### Multilingual handling

Transcripts may be English, Hindi, or Hinglish (Roman Hindi). The heuristic path carries extensive regex tables in `analyzer.py` for Hinglish/Devanagari assignment phrasing (`karega`, `karna hai`, `main karunga`, etc.), due-date normalization (`kal`→Tomorrow, `somvar`→Monday, …), and owner alias canonicalization. The LLM system prompt encodes the same normalization rules. Output is always normalized to English.

## Conventions

- Every module starts with `from __future__ import annotations`; domain objects are frozen dataclasses. Follow this when adding modules.
- The package is async throughout; `_maybe_await` in the orchestrator lets `notify` be sync (tests) or async (the bot).
- Tests use hand-rolled fakes (e.g. `FakeFireflies`), not mocking libraries, and assert on exact output strings/tuples — when changing formatter or extraction output, update the corresponding assertions.
- Discord slash-command quirk: `/todos` cannot be both a top-level command and a subcommand group, so owner filtering is exposed as `/todos name:<name>` plus a separate `/todos-mine <name>`. Don't "fix" this into a subcommand group.
