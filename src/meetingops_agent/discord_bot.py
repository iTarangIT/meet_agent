from __future__ import annotations

import logging
import random
from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks

from .analyzer import TranscriptAnalyzer, _mention_for, _normalize_due
from .config import Settings
from .dates import anchor_due, today_in_tz
from .fireflies import FirefliesClient, FirefliesRateLimitError
from .formatters import (
    format_digest_messages,
    format_meeting_messages,
    format_open_tasks,
    format_summary_and_decisions,
    format_transcript,
    meeting_choices,
    truncate_discord,
)
from .orchestrator import MeetingOpsOrchestrator
from .runtime import RuntimeStore
from .store import MeetingStore

logger = logging.getLogger(__name__)

# discord.py requires a concrete time at decoration; overridden from settings in setup_hook.
_DEFAULT_DIGEST_TIME = time(hour=9, minute=30, tzinfo=ZoneInfo("Asia/Kolkata"))


MEETING_PICKER_LIMIT = 5


def should_post_digest(weekday: int, days: frozenset[int]) -> bool:
    """Whether the digest should post on this weekday (Mon=0 .. Sun=6)."""
    return weekday in days


class MeetingPicker(discord.ui.View):
    """Dropdown of the recent meetings; picking one posts its action items."""

    def __init__(self, bot: "MeetingOpsBot", choices: list[tuple[str, str, str]]):
        super().__init__(timeout=180)
        self.bot = bot
        select = discord.ui.Select(
            placeholder="Pick a meeting to see its action items…",
            options=[
                discord.SelectOption(label=label, description=description, value=meeting_id)
                for label, description, meeting_id in choices
            ],
        )
        select.callback = self._on_pick
        self.add_item(select)
        self._select = select

    async def _on_pick(self, interaction: discord.Interaction) -> None:
        meeting_id = self._select.values[0]
        analysis = self.bot.store.get_analysis(meeting_id)
        if analysis is None:
            await interaction.response.send_message(f"⚠️ Meeting {meeting_id} is no longer stored.", ephemeral=True)
            return
        await interaction.response.defer()
        limit = self.bot.settings.discord_message_limit
        messages = [truncate_discord(m, limit) for m in format_meeting_messages(analysis, limit)]
        # The picker is ephemeral, and follow-ups to it inherit that; send to the
        # channel so the meeting's tasks are visible to the whole team.
        channel = interaction.channel
        for message in messages:
            if channel and hasattr(channel, "send"):
                await channel.send(message)
            else:
                await interaction.followup.send(message)


def llm_status_line(settings: Settings) -> str:
    providers = settings.llm_providers()
    if not providers:
        return "LLM extraction: DEGRADED — heuristic-only (no API key set)"
    primary = providers[0]
    line = f"LLM extraction: ACTIVE (model={primary.model}, base={primary.base_url})"
    fallbacks = [p.model for p in providers[1:]]
    if fallbacks:
        line += f" | fallbacks: {' -> '.join(fallbacks)}"
    return line


async def run_sync(orchestrator) -> str:
    if orchestrator is None:
        return "⏳ Bot is still starting up; try again in a moment."
    try:
        count = await orchestrator.poll_once()
    except FirefliesRateLimitError as exc:
        retry_text = exc.retry_after.isoformat() if exc.retry_after else "later"
        return f"⏳ Fireflies rate limit reached. Try again after {retry_text}."
    except Exception as exc:
        logger.exception("Manual sync failed")
        return f"🚨 Sync failed: {type(exc).__name__}: {exc}"
    if count == 0:
        return "✅ No new meetings to post."
    return f"✅ Synced: {count} new meeting(s) posted."


class MeetingOpsBot(commands.Bot):
    def __init__(self, settings: Settings):
        intents = discord.Intents.default()
        super().__init__(command_prefix="!", intents=intents)
        self.settings = settings
        self.http_session: aiohttp.ClientSession | None = None
        self.meeting_store = MeetingStore(settings.database_path)
        self.store = RuntimeStore(store=self.meeting_store)
        self.orchestrator: MeetingOpsOrchestrator | None = None
        self.notification_channel_id: int | None = settings.discord_channel_id
        self._last_sync_failure: str | None = None

    async def setup_hook(self) -> None:
        timeout = aiohttp.ClientTimeout(total=120, connect=10, sock_connect=10, sock_read=120)
        self.http_session = aiohttp.ClientSession(timeout=timeout)
        self.store.hydrate()
        logger.info(llm_status_line(self.settings))
        fireflies = FirefliesClient(
            self.settings.fireflies_api_key,
            self.http_session,
            self.settings.fireflies_api_url,
            max_retries=self.settings.fireflies_max_retries,
            retry_base_seconds=self.settings.fireflies_retry_base_seconds,
        )
        analyzer = TranscriptAnalyzer(
            session=self.http_session,
            discord_user_mapping=self.settings.discord_user_mapping,
            providers=self.settings.llm_providers(),
        )
        self.orchestrator = MeetingOpsOrchestrator(
            fireflies=fireflies,
            analyzer=analyzer,
            store=self.store,
            notify=self.notify_default_channel,
            message_limit=self.settings.discord_message_limit,
            transcript_limit=self.settings.fireflies_transcript_limit,
        )
        register_commands(self)
        if self.settings.discord_guild_id:
            guild = discord.Object(id=self.settings.discord_guild_id)
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
        else:
            await self.tree.sync()
        base = self.settings.fireflies_poll_seconds
        if base > 0:
            jitter = random.uniform(0, min(15, base * 0.1))
            self.fireflies_poll.change_interval(seconds=base + jitter)
            self.fireflies_poll.start()
            logger.info("Automatic Fireflies polling enabled every ~%ss", base)
        else:
            logger.info("Automatic polling disabled (FIREFLIES_POLL_SECONDS=0); use /meeting sync")
        if self.settings.daily_digest_enabled and self.settings.discord_channel_id:
            self.daily_digest.change_interval(time=self.settings.digest_time_obj())
            if not self.daily_digest.is_running():
                self.daily_digest.start()
            logger.info(
                "Daily digest enabled at %s %s (days=%s)",
                self.settings.daily_digest_time,
                self.settings.daily_digest_tz,
                sorted(self.settings.daily_digest_days),
            )
        else:
            logger.info(
                "Daily digest disabled (enabled=%s, channel_set=%s)",
                self.settings.daily_digest_enabled,
                self.settings.discord_channel_id is not None,
            )

    async def close(self) -> None:
        if self.daily_digest.is_running():
            self.daily_digest.cancel()
        if self.http_session:
            await self.http_session.close()
        try:
            self.meeting_store.close()
        except Exception:
            logger.exception("Error closing MeetingStore")
        await super().close()

    def build_digest_messages(self) -> list[str]:
        """The morning post: action items of every meeting since the last digest."""
        return format_digest_messages(
            self.store.meetings_since_digest(), self.settings.discord_message_limit
        )

    async def post_daily_digest(self) -> bool:
        """Post the digest to the configured channel (NOT the mutable command channel)."""
        channel_id = self.settings.discord_channel_id
        if not channel_id:
            logger.warning("Daily digest skipped: DISCORD_CHANNEL_ID not set")
            return False
        channel = self.get_channel(channel_id)
        if channel is None:
            try:
                channel = await self.fetch_channel(channel_id)
            except Exception:
                channel = None
        if not (channel and hasattr(channel, "send")):
            logger.warning("Daily digest skipped: channel %s not reachable", channel_id)
            return False
        messages = self.build_digest_messages()
        for message in messages:
            await channel.send(truncate_discord(message, self.settings.discord_message_limit))
        # Advance the watermark only after a real digest lands, so tomorrow's post
        # starts from here. (/digest previews without advancing it.)
        self.store.mark_digest_posted()
        logger.info("Daily digest posted (%d message(s))", len(messages))
        return True

    @tasks.loop(time=_DEFAULT_DIGEST_TIME)
    async def daily_digest(self) -> None:
        weekday = datetime.now(ZoneInfo(self.settings.daily_digest_tz)).weekday()
        if not should_post_digest(weekday, self.settings.daily_digest_days):
            return
        try:
            await self.post_daily_digest()
        except Exception:
            logger.exception("Daily digest post failed")

    @daily_digest.before_loop
    async def _before_daily_digest(self) -> None:
        await self.wait_until_ready()

    async def notify_default_channel(self, message: str) -> bool:
        if not self.notification_channel_id:
            return False
        channel = self.get_channel(self.notification_channel_id)
        if channel is None:
            try:
                channel = await self.fetch_channel(self.notification_channel_id)
            except Exception:
                channel = None
        if channel and hasattr(channel, "send"):
            await channel.send(truncate_discord(message, self.settings.discord_message_limit))
            return True
        return False

    @tasks.loop(seconds=300)
    async def fireflies_poll(self) -> None:
        if not self.orchestrator:
            return
        try:
            await self.orchestrator.poll_once()
            self._last_sync_failure = None
            if self.fireflies_poll.seconds != self.settings.fireflies_poll_seconds:
                self.fireflies_poll.change_interval(seconds=self.settings.fireflies_poll_seconds)
        except FirefliesRateLimitError as exc:
            retry_text = exc.retry_after.isoformat() if exc.retry_after else "later"
            if exc.retry_after:
                pause_seconds = max(int((exc.retry_after - datetime.now(timezone.utc)).total_seconds()), self.settings.fireflies_poll_seconds)
                self.fireflies_poll.change_interval(seconds=pause_seconds)
            message = (
                "🚨 Fireflies Sync Failed\n"
                "Reason: Fireflies API rate limit reached.\n"
                f"Retry After: {retry_text}\n"
                "Action: MeetingOps has paused Fireflies polling until the retry time. "
                "Use a fresh/rotated Fireflies API key or wait for the quota window to reset."
            )
            if message != self._last_sync_failure:
                self._last_sync_failure = message
                await self.notify_default_channel(message)
        except Exception as exc:
            message = f"🚨 Fireflies Sync Failed\nReason: {type(exc).__name__}: {exc}"
            if message != self._last_sync_failure:
                self._last_sync_failure = message
                await self.notify_default_channel(message)


def register_commands(bot: MeetingOpsBot) -> None:
    async def send_text(interaction: discord.Interaction, text: str, ephemeral: bool = False) -> None:
        text = truncate_discord(text, bot.settings.discord_message_limit)
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=ephemeral)
        else:
            await interaction.response.send_message(text, ephemeral=ephemeral)

    async def send_messages(interaction: discord.Interaction, messages: list[str]) -> None:
        """Send a multi-message block: first as the reply, the rest as follow-ups."""
        for message in messages:
            await send_text(interaction, message)

    @bot.tree.error
    async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
        original = getattr(error, "original", error)
        await send_text(interaction, f"⚠️ Command failed safely.\nError: {type(original).__name__}: {original}", ephemeral=True)

    meeting = app_commands.Group(name="meeting", description="MeetingOps transcript commands")

    @meeting.command(name="latest", description="Pick one of the recent meetings to see its action items")
    async def latest(interaction: discord.Interaction):
        bot.notification_channel_id = interaction.channel_id
        analyses = bot.store.recent_analyses(MEETING_PICKER_LIMIT)
        if not analyses:
            hint = (
                "\n\nLast sync status:\n" + bot._last_sync_failure
                if bot._last_sync_failure
                else " Fireflies may still be processing the transcript, or the next poll has not run yet."
            )
            await send_text(interaction, "No meetings stored yet." + hint)
            return
        choices = meeting_choices(analyses, bot.store.open_task_counts())
        await interaction.response.send_message(
            f"🗂️ Last {len(choices)} meeting(s) — pick one:",
            view=MeetingPicker(bot, choices),
            ephemeral=True,
        )

    @meeting.command(name="summary", description="Return latest meeting summary and decisions")
    async def summary(interaction: discord.Interaction):
        bot.notification_channel_id = interaction.channel_id
        analysis = bot.store.latest
        if analysis:
            await send_text(interaction, format_summary_and_decisions(analysis))
        elif bot._last_sync_failure:
            await send_text(interaction, "No meeting summaries in current runtime yet.\n\nLast sync status:\n" + bot._last_sync_failure)
        else:
            await send_text(interaction, "No meeting summaries in current runtime yet. Fireflies may still be processing the transcript, or the next poll has not run yet.")

    @meeting.command(name="sync-status", description="Show current Fireflies sync status")
    async def sync_status(interaction: discord.Interaction):
        bot.notification_channel_id = interaction.channel_id
        latest = bot.store.latest
        lines = ["🔄 MeetingOps Sync Status"]
        lines.append(f"Processed meetings this runtime: {len(bot.store.analyses)}")
        lines.append(f"Pending in-memory tasks: {len(bot.store.pending_tasks())}")
        lines.append(f"Latest meeting: {latest.title if latest else 'None'}")
        lines.append(f"Poll interval seconds: {bot.fireflies_poll.seconds}")
        if bot._last_sync_failure:
            lines.append("")
            lines.append("Last sync issue:")
            lines.append(bot._last_sync_failure)
        else:
            lines.append("Last sync issue: None recorded in this runtime")
        await send_text(interaction, "\n".join(lines))

    @meeting.command(name="transcript", description="Return transcript link or transcript excerpt")
    async def transcript(interaction: discord.Interaction):
        bot.notification_channel_id = interaction.channel_id
        analysis = bot.store.latest
        await send_text(interaction, format_transcript(analysis) if analysis else "No transcript in current runtime yet.")

    @meeting.command(name="search", description="Search current runtime transcripts")
    @app_commands.describe(keyword="Keyword to search")
    async def search(interaction: discord.Interaction, keyword: str):
        bot.notification_channel_id = interaction.channel_id
        matches = bot.store.search(keyword)
        if not matches:
            await send_text(interaction, f"No current-runtime meeting transcripts matched: {keyword}")
            return
        lines = [f"Found {len(matches)} meeting(s) for: {keyword}"]
        for item in matches[:10]:
            lines.append(f"• {item.title} ({item.date or 'date unknown'})")
        await send_text(interaction, "\n".join(lines))

    @meeting.command(name="sync", description="Fetch and post new Fireflies transcripts now")
    async def sync(interaction: discord.Interaction):
        bot.notification_channel_id = interaction.channel_id
        await interaction.response.defer()
        status = await run_sync(bot.orchestrator)
        await send_text(interaction, status)

    bot.tree.add_command(meeting)

    @bot.tree.command(name="todos", description="Return all open tasks, optionally filtered by owner")
    @app_commands.describe(name="Optional owner name, equivalent to /todos mine <name>")
    async def todos(interaction: discord.Interaction, name: str | None = None):
        bot.notification_channel_id = interaction.channel_id
        tasks = bot.store.open_tasks(name)
        heading = f"📌 Open Tasks for {name}" if name else "📌 Open Tasks"
        await send_text(interaction, heading + "\n" + format_open_tasks(tasks))

    @bot.tree.command(name="todos-mine", description="Return open tasks assigned to a specific person")
    @app_commands.describe(name="Owner name")
    async def todos_mine(interaction: discord.Interaction, name: str):
        bot.notification_channel_id = interaction.channel_id
        tasks = bot.store.open_tasks(name)
        await send_text(interaction, f"📌 Open Tasks for {name}\n" + format_open_tasks(tasks))

    task_group = app_commands.Group(name="task", description="Add, complete, reschedule, or remove tasks")

    @task_group.command(name="add", description="Add a task manually")
    @app_commands.describe(owner="Who owns this task", task="What needs to be done", due="Optional due date, e.g. Friday or kal")
    async def task_add(interaction: discord.Interaction, owner: str, task: str, due: str | None = None):
        bot.notification_channel_id = interaction.channel_id
        label = _normalize_due(due) if due else "Not specified"
        due_date = anchor_due(label, today_in_tz(bot.settings.daily_digest_tz))
        mention = _mention_for(owner, bot.settings.discord_user_mapping)
        new_id = bot.store.add_manual_task(owner, task.strip(), label, due_date, mention)
        when = f" — by {label}" if label != "Not specified" else " — no deadline"
        await send_text(interaction, f"✅ Added [#{new_id}] {task.strip()} for {owner}{when}", ephemeral=True)

    @task_group.command(name="done", description="Mark a task complete")
    @app_commands.describe(id="Task id shown in /todos")
    async def task_done(interaction: discord.Interaction, id: int):
        ok = bot.store.complete_task(id)
        await send_text(interaction, f"✅ Marked [#{id}] done." if ok else f"⚠️ No task #{id}.", ephemeral=True)

    @task_group.command(name="remove", description="Delete a task")
    @app_commands.describe(id="Task id shown in /todos")
    async def task_remove(interaction: discord.Interaction, id: int):
        ok = bot.store.remove_task(id)
        await send_text(interaction, f"🗑️ Removed [#{id}]." if ok else f"⚠️ No task #{id}.", ephemeral=True)

    @task_group.command(name="due", description="Reschedule a task's due date")
    @app_commands.describe(id="Task id shown in /todos", due="New due date, e.g. Monday or kal")
    async def task_due(interaction: discord.Interaction, id: int, due: str):
        label = _normalize_due(due)
        due_date = anchor_due(label, today_in_tz(bot.settings.daily_digest_tz))
        ok = bot.store.set_task_due(id, label, due_date)
        await send_text(interaction, f"📅 [#{id}] now due {label}." if ok else f"⚠️ No task #{id}.", ephemeral=True)

    bot.tree.add_command(task_group)

    @bot.tree.command(name="digest", description="Preview the morning task post now")
    async def digest_cmd(interaction: discord.Interaction):
        bot.notification_channel_id = interaction.channel_id
        await interaction.response.defer()
        # A preview: it does not advance the digest watermark.
        await send_messages(interaction, bot.build_digest_messages())
