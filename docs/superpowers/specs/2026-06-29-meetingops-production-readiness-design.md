# MeetingOps Agent — Production Readiness Design

- **Date:** 2026-06-29
- **Status:** Approved for spec review
- **Author:** Claude (with it@itarang.com)
- **Scope:** Lightweight persistence + logging/observability + robustness/error-handling + extraction reliability. **Out of scope:** CI, Docker/systemd packaging, LLM provider change, external DB/Redis.

## 1. Background & problem

MeetingOps Agent polls Fireflies for completed transcripts, extracts meeting intelligence (summary, decisions, blockers, action items), and posts one summary per meeting to Discord. It runs in production at `/opt/hermes/meetingops-agent` as a bare `uv run meetingops-agent` process supervised by the Hermes parent (`python3 ./hermes`), Python 3.13.5, uv 0.11.6.

The triggering incident: Hindi (Devanagari-script) meetings post **raw transcript lines** as the "summary" with no decisions and no action items, while English meetings look correct.

### 1.1 Confirmed root cause

Live diagnosis of the Hermes deployment confirmed **`OPENAI_API_KEY` is not set** in `/opt/hermes/meetingops-agent/.env` (along with `OPENAI_MODEL`, `OPENAI_BASE_URL`). Consequently `TranscriptAnalyzer.analyze` (`analyzer.py:74`) always takes the deterministic heuristic path, which only understands **English and romanized Hinglish** — not Devanagari script. The heuristic summary (`_summary`, `analyzer.py:596`) simply echoes the first ~8 raw sentences, which is exactly the observed output. The silent `except Exception: pass` (`analyzer.py:77-79`) and total absence of logging meant this degraded state was invisible.

### 1.2 Secondary problems confirmed in the live environment

1. **Mention mapping broken.** `DISCORD_USER_MAPPING` keys are first-names (`"Aditya"`) but Fireflies speaker names are full names (`"Aditya Tile"`), so `_mention_for` (`analyzer.py:649`) never matches → no pings. Additionally `"Apporv"` is a typo for `Apoorv` Gupta.
2. **Fireflies rate-limiting and transient 5xx are active.** Recent bot alarms include `429 rate limit` and `HTTP 520` (Cloudflare transient). The poll runs every **60s** (`FIREFLIES_POLL_SECONDS=60`, vs README default 300) with `TRANSCRIPT_LIMIT=5`. Transient 520s are alarmed as hard failures with no retry.
3. **No retrievable logs.** stdout/stderr is piped into the Hermes parent; there is no journald, docker, or log file. Any logging must also write to a **rotating file** in the app dir to be useful.
4. **Data-loss bugs** (from initial code review): a meeting is marked processed before a confirmed Discord post; autonomous posts are dropped when no channel is configured; `FirefliesRateLimitError` raised from `get_transcript` is swallowed as a per-transcript failure; `format_meeting` never renders the extracted blockers.

### 1.3 LLM provider decision

We evaluated how the running service should obtain LLM extraction:
- **Hermes runtime gateway** — investigated and **does not exist**. Hermes calls upstream providers in-process; it exposes no local HTTP/LLM endpoint a child can call.
- **Reuse Hermes's Codex/gpt-5.5 access** — rejected for a background service: it's the OpenAI Responses API (not chat-completions), authed with a refreshing ChatGPT OAuth token, on an endpoint intended for interactive coding. Fragile and unsuitable for unattended use.
- **Reuse Hermes's OpenRouter/Anthropic keys** — viable (both keys exist in `/opt/data/.env`), OpenAI-compatible via OpenRouter.
- **Decision (chosen): the service uses its own OpenAI API key directly.** This matches the existing code exactly (default `OPENAI_BASE_URL=https://api.openai.com/v1`, default model `gpt-4o-mini`) with **zero transport changes**. Cost on `gpt-4o-mini` is ~$0.002–0.003 per meeting (LLM called once per new meeting only), so a $5 balance covers ~1,500–2,500 meetings. Model is a one-line change if higher quality is needed.

## 2. Goals / non-goals

**Goals**
- Extraction is reliable and multilingual (English, romanized Hinglish, Devanagari Hindi), and the system **loudly reports** when it is in a degraded (heuristic-only) state.
- State survives restarts via a lightweight local store; no meeting summary is lost on a transient Discord/Fireflies error, and no meeting is re-posted after restart.
- The service emits structured logs to a rotating file + stdout, so failures are diagnosable in the Hermes environment.
- Transient Fireflies errors are retried with backoff and do not spam Discord; genuine rate limits pause polling cleanly.

**Non-goals**
- No CI pipeline, no Docker/systemd packaging.
- No LLM provider change — keep the OpenAI-compatible `/chat/completions` integration.
- No external database, Redis, or message queue.
- No attempt to make the regex heuristics fully understand Devanagari — the LLM is the multilingual answer; heuristics remain a best-effort English/Roman-Hindi fallback.

## 3. Design

The system stays a single in-process asyncio service. Data flow is unchanged (Fireflies → analyzer → store → formatters → Discord); we add a durability layer beneath the store, a logging layer, retry/backoff in the Fireflies client, and reliability fixes in the orchestrator and bot.

### 3.A Extraction reliability

1. **Startup visibility.** At startup, log exactly one of:
   - `LLM extraction: ACTIVE (model=<model>, base=<base_url>)`, or
   - `LLM extraction: DEGRADED — heuristic-only (OPENAI_API_KEY not set)`.
   This is logged from `MeetingOpsBot.setup_hook` after the analyzer is constructed.
2. **No more silent fallback.** Replace `except Exception: pass` in `analyzer.analyze` with:
   `logger.warning("LLM extraction failed for meeting %s; falling back to heuristics: %s", transcript.id, exc)` then fall back. A counter of LLM failures is logged each poll.
3. **Prompt: Devanagari-aware + English-everywhere output.** Rewrite the system prompt in `_analyze_with_llm` so that:
   - It states the transcript may be English, romanized Hinglish, **or Hindi in Devanagari script**, with at least one Devanagari assignment example alongside the romanized ones.
   - **All output values are written in English** regardless of input language/script — `meetingSummary`, `decisions`, `blockers`, `task`, and `constraint` are translated to natural English, and people's names are transliterated to Latin script.
   - **Critical carve-out:** the `evidence` field is the single exception — it must be copied **verbatim** from the transcript in its original language/script, because `_analysis_from_parsed` validates each item by checking `evidence` appears in the transcript text (`analyzer.py:159`). If the model translated evidence, every action item would fail that check and be silently discarded. The prompt must explicitly forbid translating `evidence`.
   - Due-date normalization table is extended to cover Devanagari spellings (कल=Tomorrow, सोमवार=Monday, …) in addition to the romanized forms already present.
   - The `requiredSchema` and the per-item instructions add the new `constraint` field (explicit dependency/condition in English, else null; never guessed).
   The full proposed prompt text is captured in the implementation plan.
4. **Owner → mention matching.** Update `_mention_for` (and `_canonical_owner`) so an owner like `"Aditya Tile"` matches a mapping key `"Aditya"`: compare against the full owner string **and** its first whitespace-delimited token, case-insensitively. (This cannot fix the `"Apporv"` misspelling — that is an ops config fix, see §6.)
5. **New `constraint` field.** `ActionItem` gains an optional `constraint: str | None` — a blocking dependency/condition explicitly stated in the meeting (e.g. "after the DB schema is finalized", "if budget is approved"). It is governed by the **same never-invent rule** as everything else: extracted only when the transcript states it explicitly, otherwise `None` (never guessed). The LLM `requiredSchema` and system prompt add this field with examples; the heuristic path leaves it `None` unless a clear dependency cue is matched. Constraint is normalized to English like all other output.

### 3.E Discord output format (lean, summary-first, grouped-by-person)

The posted message is simplified to exactly four parts in this order: **Meeting, Date, Summary, Tasks (grouped by owner).** Key Decisions, Blockers, and Participants are **removed from the default post** (they are still extracted and persisted to the store, so they remain available to slash-command queries and future use — only the rendering drops them).

Target shape:
```
📋 Meeting: <title>
📅 Date: <dd/mm/yyyy>

📝 Summary
• ...
• ...

📌 Tasks

👤 Aditya
• Build the API — by Friday; after DB schema is finalized
• Write tests — by Monday

👤 Kartik
• Deploy staging — by Wednesday
```

- `format_meeting` is reduced to the four sections above. The summary stays a bulleted block.
- `format_action_items` is rewritten to **group trusted items by owner** (preserving first-seen owner order, and item order within each owner). For each owner it emits the owner header (`👤 <discordMention or owner>`) followed by one bullet per task.
- Each task bullet is a single line: `• <task> — <timeline>[; <constraint>]`
  - `timeline` is the due date rendered as `by <due>` when a real due date exists, else `no deadline`.
  - `constraint`, when present, is appended after `; ` (e.g. `• Build the API — by Friday; after DB schema is finalized`). When `constraint` is `None` it is omitted entirely.
- **Evidence is dropped from the Discord display** but is still stored and still validated internally against the transcript — the never-invent invariant is unchanged; only the rendering is leaner.
- Empty state: when no trusted items exist, emit `"No action items were assigned during this meeting."` under the Tasks header.

This is a formatter-only change plus the new `constraint` field; the analyzer's trust gating (confidence ≥ 0.85, evidence present) and the extraction of decisions/blockers/participants are all untouched. **Existing formatter tests that assert the old `Task:`/`Due:`/`Evidence:` blocks and the Decisions/Participants sections will be updated to the new layout** (per the convention that output-string tests move with the format).

### 3.B Persistence (`store.py` — new)

A new `MeetingStore` class wraps a SQLite database (stdlib `sqlite3`) at `DATABASE_PATH` (default `./data/meetingops.db`). The data dir is created on startup and also holds the log file.

**Tables**
- `processed_meetings(meeting_id TEXT PRIMARY KEY, title TEXT, processed_at TEXT, posted INTEGER NOT NULL DEFAULT 0)`
- `analyses(meeting_id TEXT PRIMARY KEY, payload TEXT NOT NULL, date TEXT, created_at TEXT)` — `payload` is the full JSON-serialized `MeetingAnalysis`, **including its action items** (with the new `constraint` field). `RuntimeStore` rehydrates pending tasks from this payload, so no separate action-items table is needed.
- `transcripts(meeting_id TEXT PRIMARY KEY, payload TEXT NOT NULL)` — JSON-serialized `Transcript`, needed so `/meeting search` and `/meeting transcript` work after a restart.

**Serialization.** Add `to_dict`/`from_dict` round-trip helpers for `Transcript`, `ActionItem`, and `MeetingAnalysis` in `models.py` (full fidelity, unlike the lossy `to_structured_json`). `MeetingStore` uses these.

**Integration.** `RuntimeStore` keeps its existing in-memory API (`latest`, `pending_tasks`, `search`, `add`) so all callers in `discord_bot.py` and `runtime.py` are unchanged. It gains an optional `store: MeetingStore | None`:
- On startup, `RuntimeStore.hydrate()` loads all persisted analyses/transcripts/tasks/processed-IDs into memory.
- `RuntimeStore.add()` writes through to `MeetingStore`.
- New helpers: `save_analysis(transcript, analysis, posted=False)`, `mark_posted(meeting_id)`, `unposted_analyses()`.

SQLite calls are synchronous; at this data volume (a few rows per poll) the blocking cost is negligible. If it ever matters we can move writes to a thread executor — noted as a future option, not built now.

### 3.C Logging & observability

Configure logging once at the entrypoint (`main.py`), in a small `logging_setup.py`:
- Root level from `LOG_LEVEL` (default `INFO`).
- Format: `%(asctime)s %(levelname)s %(name)s %(message)s`.
- Two handlers: `StreamHandler` (stdout) **and** `RotatingFileHandler` at `LOG_FILE` (default `<data_dir>/meetingops.log`, `maxBytes=5_000_000`, `backupCount=5`).
- Each module uses `logging.getLogger(__name__)`.

**Log points:** startup config summary (secrets redacted to present/absent), LLM active/degraded line, per-poll summary (`found=N processed=M posted=P failed=F`), LLM fallback warnings, Fireflies retry/backoff attempts and final errors, Discord post success/failure, graceful-shutdown notice. All previously-silent `except` blocks gain a log line.

### 3.D Robustness

1. **Mark processed only after a confirmed post.** New poll flow in `orchestrator.poll_once`:
   - First, retry posting any `unposted_analyses()` from the store; on success call `mark_posted`.
   - Then for each listed row: skip if already posted; if an analysis already exists but is unposted it was handled above; otherwise `get_transcript` → `analyze` → `save_analysis(..., posted=False)` (durable) → `notify` → `mark_posted`.
   - Analysis is persisted **before** posting, so an LLM/analysis result is never lost; the meeting is "done" only once posted.
2. **Rate limit propagation.** In `poll_once`, let `FirefliesRateLimitError` propagate to the bot loop (which already pauses polling until `retry_after`). Only **other** exceptions are caught per-transcript and reported as `Transcript Processing Failed`.
3. **Transient Fireflies errors retried.** In `FirefliesClient._graphql`, classify HTTP **5xx (incl. 520)** and network/`aiohttp` errors as transient → retry with exponential backoff + jitter, up to `FIREFLIES_MAX_RETRIES` (default 3, base `FIREFLIES_RETRY_BASE_SECONDS=2`). HTTP **429**/GraphQL `too_many_requests` raise `FirefliesRateLimitError` immediately (no retry). Only after retries are exhausted does a transient error surface as a sync failure. The bot's existing identical-message de-dup (`_last_sync_failure`) is retained.
4. **No dropped posts when channel unset.** If `notify` cannot post because no channel is configured, the meeting stays unposted+durable and is retried next poll; log a single warning, do **not** alarm Discord.
5. **Output format simplified.** `format_meeting` renders only Meeting, Date, Summary, and per-person Tasks (see §3.E). Decisions, blockers, and participants are still extracted and persisted but no longer appear in the default post. (This supersedes the earlier plan to add a rendered Blockers section.)
6. **Poll cadence / manual-only mode.** The code default is 300s (`config.py:35`); the live `60` comes from the `.env` override and is what trips the rate limit. Setting `FIREFLIES_POLL_SECONDS=0` **disables the automatic poll loop entirely** — the service then only calls Fireflies on demand via `/meeting sync` (see §3.F). When the loop is enabled (>0), add small random jitter at the start of each poll to avoid synchronized bursts. (Config parsing must preserve a literal `0` rather than coercing it to the default.)
7. **Graceful shutdown.** Rely on discord.py's built-in SIGINT/SIGTERM handling, which invokes `Bot.close()`. The overridden `close()` closes the aiohttp session **and** the SQLite store. Hermes terminates children via signals, so closing the DB connection cleanly matters.

### 3.F Manual sync command (`/meeting sync`)

To avoid rate-limit-inducing constant polling on a host that cannot receive Fireflies webhooks (no public ingress), the primary trigger is a manual Discord command. `/meeting sync` runs exactly one `orchestrator.poll_once()` and replies with a short status (e.g. `Synced: 1 new meeting posted` / `No new meetings` / a rate-limit notice). A testable `MeetingOpsBot.run_sync() -> str` helper performs the poll and formats the status; the slash-command callback just calls it and sends the result. Fireflies is thus contacted only when the user runs `/sync` after a meeting, eliminating idle polling. The automatic loop remains available (set `FIREFLIES_POLL_SECONDS>0`) for anyone who wants it, but prod runs manual-only (`=0`).

## 4. New / changed configuration

| Env var | Default | Purpose |
|---|---|---|
| `OPENAI_API_KEY` | (unset) | Required for LLM extraction; if unset → DEGRADED mode (logged loudly). |
| `OPENAI_MODEL` | `gpt-4o-mini` | Existing. |
| `OPENAI_BASE_URL` | `https://api.openai.com/v1` | Existing. |
| `DATABASE_PATH` | `./data/meetingops.db` | SQLite persistence file. |
| `LOG_LEVEL` | `INFO` | Root log level. |
| `LOG_FILE` | `<data_dir>/meetingops.log` | Rotating file log target. |
| `FIREFLIES_MAX_RETRIES` | `3` | Transient-error retry attempts. |
| `FIREFLIES_RETRY_BASE_SECONDS` | `2` | Backoff base. |
| `FIREFLIES_POLL_SECONDS` | `300` (code default) | Auto-poll cadence; jitter added in code. **`0` disables the auto-poll loop (manual `/sync` only).** Prod sets this to `0`. |

`.env.example` is updated to document all of these.

## 5. Testing (minimal, per scope)

Keep hand-rolled fakes (no new deps); the existing suite must stay green. Add focused tests:
- `MeetingStore` round-trip: save analysis + transcript, hydrate a fresh `RuntimeStore`, assert `latest`/`pending_tasks`/`search` return the persisted data.
- `posted` flag lifecycle: `save_analysis(posted=False)` → `unposted_analyses()` returns it → `mark_posted` → it no longer does.
- Orchestrator: when `notify` raises, the meeting is **not** marked posted; on the next poll it is retried and posted (no re-analysis / no duplicate post).
- Orchestrator: `FirefliesRateLimitError` from `get_transcript` propagates out of `poll_once` (not swallowed).
- Fireflies client: a 520 then 200 succeeds after retry; a 429 raises `FirefliesRateLimitError` immediately.
- Formatter: `format_meeting` output contains only Meeting/Date/Summary/Tasks and **not** Key Decisions / Blockers / Participants headers.
- Formatter: two tasks for the same owner render under a single `👤 <owner>` header; a task with a `constraint` renders `• <task> — by <due>; <constraint>`, and one without renders `• <task> — by <due>` (no trailing `;`).
- Mention: owner `"Aditya Tile"` resolves to the mapping key `"Aditya"`.

## 6. Rollout & required ops actions

These are config/operational changes the user performs in the Hermes environment (not code):
1. Add the OpenAI API key to `/opt/hermes/meetingops-agent/.env`: `OPENAI_API_KEY=sk-...`, `OPENAI_MODEL=gpt-4o-mini`, `OPENAI_BASE_URL=https://api.openai.com/v1`. Monitor the $5 balance; depletion will show in logs and degrade to heuristics (not crash).
2. Fix `DISCORD_USER_MAPPING`: `"Apporv"` → `"Apoorv"`.
3. Set `FIREFLIES_POLL_SECONDS=0` to disable automatic polling (manual-only mode), and run `/meeting sync` in Discord after each meeting to fetch + post new transcripts. (Anyone preferring automatic polling can instead set it to `300`+.)
4. Ensure `./data/` (or `DATABASE_PATH`'s dir) is writable by the service.
5. Restart the agent; confirm the startup log shows `LLM extraction: ACTIVE`.

## 7. Risks & notes

- **SQLite in the async loop** blocks briefly; negligible at this volume, executor offload is a future option.
- **Memory growth** (full history hydrated into memory) is unbounded over very long runtimes. Out of scope here; a retention cap can be added later since SQLite is the source of truth.
- **Restart behavior improves:** with the `posted` flag persisted, a restart no longer re-posts already-posted meetings (fixing the old "restart re-posts" risk) and no longer loses processed history.
- **Not a git repository.** The repo is not under version control locally or on the server; this spec is saved to disk but not committed. Recommend `git init` separately (not part of this scope).
