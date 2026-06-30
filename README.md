# MeetingOps Agent

Autonomous meeting intelligence bot for Fireflies transcripts and Discord.

It runs as a separate Python agent/service. It polls Fireflies every 5 minutes, ignores transcripts that are still processing, processes each completed transcript once per current runtime, creates an in-memory task list, and posts one structured summary message per meeting to Discord.

## What it does

- Understands English, Hindi, and Hinglish transcripts for common assignment/commitment language.
- Extracts meeting title, date, participants, topics, explicit decisions, explicit blockers, and trusted action items.
- Creates tasks only from explicit commitments or assignments with owner, evidence, and confidence >= 0.85.
- Never creates tasks from ideas, questions, brainstorming, complaints, general goals, missing owners, or ambiguous wording.
- Adds Discord mentions for owners when `DISCORD_USER_MAPPING` contains a matching teammate name.
- Maintains tasks only in memory for the current process runtime.
- Posts Discord summaries in the production format with evidence and confidence.
- Provides Discord slash commands for latest meeting, summaries, transcript links/excerpts, runtime search, and pending todos.
- Handles Fireflies sync failures and transcript processing failures without stopping the polling loop.

## Setup

```bash
cd /opt/hermes/meetingops-agent
cp .env.example .env
```

Edit `.env` and set:

```bash
DISCORD_BOT_TOKEN=your_discord_bot_token
FIREFLIES_API_KEY=your_fireflies_api_key
DISCORD_CHANNEL_ID=123456789012345678   # optional but recommended for autonomous posts
DISCORD_GUILD_ID=123456789012345678     # optional, faster command sync during testing
DISCORD_USER_MAPPING={"Aditya":"123456789","Rahul":"234567890","Priya":"345678901"}  # optional mentions
```

Optional LLM extraction:

```bash
OPENAI_API_KEY=your_openai_key
OPENAI_MODEL=gpt-4o-mini
```

If `OPENAI_API_KEY` is not set, the agent uses deterministic transcript-only heuristics. It still never invents owners, deadlines, or action items.

## Run

```bash
cd /opt/hermes/meetingops-agent
uv run meetingops-agent
```

For development verification:

```bash
cd /opt/hermes/meetingops-agent
uv run --extra dev pytest -q
uv run python -m compileall src tests
```

## Discord commands

Implemented commands:

- `/meeting latest` — latest full meeting summary.
- `/meeting summary` — latest summary and decisions.
- `/meeting transcript` — transcript link or excerpt.
- `/meeting search <keyword>` — search current-runtime transcripts.
- `/todos` — all current-runtime pending tasks.
- `/todos name:<name>` — pending tasks for one owner. This is the slash-command equivalent of `/todos mine <name>` while keeping `/todos` available as a top-level command.
- `/todos-mine <name>` — explicit owner filter shortcut.

Note: Discord slash commands cannot have `/todos` as both a top-level command and a subcommand group at the same time. To preserve `/todos`, this agent implements owner filtering as `/todos name:<name>` and also provides `/todos-mine <name>`.

## Discord output format

The autonomous post uses:

```text
📋 Meeting: {title}

📝 Summary
• ...

✅ Decisions
• ...

📌 Assigned Tasks
👤 <@123456789>
Task: Integrate Fireflies API
Due: Friday
Evidence: "Aditya, please integrate Fireflies API by Friday."

⚠️ Blockers
• ...

👥 Participants
• ...
```

## Runtime state

No PostgreSQL, Redis, database, or external task system is used.

All runtime state is process memory only:

- processed meeting IDs
- latest meeting analyses
- fetched transcripts
- pending action items

Restarting the process clears this memory, as requested.

## Error handling

If Fireflies polling fails, the bot posts:

```text
🚨 Fireflies Sync Failed
Reason: {error}
```

If one transcript fails during processing, the bot posts:

```text
🚨 Transcript Processing Failed
Meeting: {meetingTitle}
```

Then it continues polling future meetings.

## Fireflies API notes

The client uses the Fireflies GraphQL endpoint from `FIREFLIES_API_URL` and sends:

```text
Authorization: Bearer $FIREFLIES_API_KEY
```

The query requests recent transcripts with speakers and sentences, then fetches each unprocessed transcript by ID before analysis.
