# Deploying MeetingOps Agent to the Hermes host

> Run this **after** the production-readiness implementation is complete and the final
> review passes. The agent runs on the Hermes box at `/opt/hermes/meetingops-agent/`,
> supervised by the Hermes parent (`python3 ./hermes`) as a child (`uv run meetingops-agent`).
> Python 3.13.5, uv 0.11.6. No new dependencies were added (new code is stdlib only).

## 1. Copy the updated code to the box (no git → file copy)

From your Windows dev machine, copy the updated package onto the Hermes host. Copy the
whole package directory so every changed module goes over:

```bash
# From the project root on the dev machine (adjust user@host and path):
rsync -av --delete src/meetingops_agent/  USER@HERMES:/opt/hermes/meetingops-agent/src/meetingops_agent/
# Optionally also copy tests and the example env:
rsync -av tests/  USER@HERMES:/opt/hermes/meetingops-agent/tests/
rsync -av .env.example  USER@HERMES:/opt/hermes/meetingops-agent/.env.example
```

If you don't have rsync/scp set up, zip `src/meetingops_agent/` locally, copy the zip to
the box, and unzip it over `/opt/hermes/meetingops-agent/src/meetingops_agent/`.

**Do NOT copy your local `.env`** — the box already has its own (mode 0600). You edit it in place (step 3).

## 2. Sync the environment (safe no-op for deps) + create the data dir

On the Hermes box:

```bash
cd /opt/hermes/meetingops-agent
uv sync                       # harmless; no new deps, just verifies the env
mkdir -p data                 # SQLite DB + rotating log live here
```

Make sure `data/` is writable by the user the agent runs as.

## 3. Update `/opt/hermes/meetingops-agent/.env`

Add / change these keys (everything else stays as-is):

```bash
# --- LLM extraction (REQUIRED for Hindi/Hinglish/Devanagari → English output) ---
OPENAI_API_KEY=sk-...your key with the $5 balance...
OPENAI_MODEL=gpt-4o-mini
OPENAI_BASE_URL=https://api.openai.com/v1

# --- Manual sync mode: stop the constant polling that caused the rate limits ---
FIREFLIES_POLL_SECONDS=0       # 0 = no auto-poll; you trigger /meeting sync in Discord

# --- Persistence + logs (new; defaults are fine, shown explicitly for clarity) ---
DATABASE_PATH=./data/meetingops.db
LOG_LEVEL=INFO
# LOG_FILE defaults to ./data/meetingops.log if unset

# --- Fix the owner-mapping typo so Apoorv gets pinged ---
# In DISCORD_USER_MAPPING, change the key "Apporv" → "Apoorv".
# (You do NOT need to change first-name keys like "Aditya" to full names —
#  the new code matches a full speaker name "Aditya Tile" to the key "Aditya".)
```

## 4. Restart the agent

Restart it the way Hermes restarts its children (e.g. restart the Hermes parent, or use
whatever child-restart mechanism Hermes provides). The entrypoint is unchanged
(`uv run meetingops-agent`), so nothing about how Hermes launches it changes.

## 5. Verify it came up healthy

- **Check the new log file** (this is the big win — logs are now retrievable):
  ```bash
  tail -f /opt/hermes/meetingops-agent/data/meetingops.log
  ```
  You want to see, near startup:
  - `LLM extraction: ACTIVE (model=gpt-4o-mini, base=https://api.openai.com/v1)`
    — if it instead says `DEGRADED — heuristic-only`, the `OPENAI_API_KEY` didn't load; recheck step 3.
  - `Automatic polling disabled (FIREFLIES_POLL_SECONDS=0); use /meeting sync`
  - `Hydrated N analyses, M transcripts from store` (0/0 on the very first run — that's fine).

- **In Discord**, after a meeting finishes processing in Fireflies, run:
  ```
  /meeting sync
  ```
  The bot replies `✅ Synced: 1 new meeting(s) posted.` (or `No new meetings to post.`)
  and posts the summary in the lean per-person format.

## 6. Ongoing

- After each meeting, run `/meeting sync` to fetch + post it (no more idle polling = no rate limits).
- Watch the OpenAI balance: at ~$0.002–0.003/meeting, $5 ≈ 1,500–2,500 meetings. When it
  runs out, the log shows the LLM failure and the bot degrades to heuristics (it won't crash).
- State now survives restarts: processed meetings, analyses, and transcripts persist in
  `data/meetingops.db`, so a restart no longer re-posts old meetings or loses history.

## Notes specific to your setup
- **stdout still goes to the Hermes parent** — that's why the rotating file log in `data/`
  matters; it's your retrievable log source.
- **No git** means future updates are also file-copies (repeat steps 1–4). If you ever want
  one-command updates and rollback, initialising a git repo here would enable that.
