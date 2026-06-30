from __future__ import annotations

import logging
import random
from datetime import datetime, timezone

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks

from .analyzer import TranscriptAnalyzer
from .config import Settings
from .fireflies import FirefliesClient, FirefliesRateLimitError
from .formatters import format_action_items, format_meeting, format_summary_and_decisions, format_transcript, truncate_discord
from .orchestrator import MeetingOpsOrchestrator
from .runtime import RuntimeStore
from .store import MeetingStore

logger = logging.getLogger(__name__)


def llm_status_line(settings: Settings) -> str:
    if settings.openai_api_key:
        return f"LLM extraction: ACTIVE (model={settings.openai_model}, base={settings.openai_base_url})"
    return "LLM extraction: DEGRADED — heuristic-only (OPENAI_API_KEY not set)"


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
            self.http_session,
            self.settings.openai_api_key,
            self.settings.openai_base_url,
            self.settings.openai_model,
            self.settings.discord_user_mapping,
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

    async def close(self) -> None:
        if self.http_session:
            await self.http_session.close()
        try:
            self.meeting_store.close()
        except Exception:
            logger.exception("Error closing MeetingStore")
        await super().close()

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

    @bot.tree.error
    async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
        original = getattr(error, "original", error)
        await send_text(interaction, f"⚠️ Command failed safely.\nError: {type(original).__name__}: {original}", ephemeral=True)

    meeting = app_commands.Group(name="meeting", description="MeetingOps transcript commands")

    @meeting.command(name="latest", description="Return latest meeting summary")
    async def latest(interaction: discord.Interaction):
        bot.notification_channel_id = interaction.channel_id
        analysis = bot.store.latest
        if analysis:
            await send_text(interaction, format_meeting(analysis))
        elif bot._last_sync_failure:
            await send_text(interaction, "No meeting summaries in current runtime yet.\n\nLast sync status:\n" + bot._last_sync_failure)
        else:
            await send_text(interaction, "No meeting summaries in current runtime yet. Fireflies may still be processing the transcript, or the next poll has not run yet.")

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

    @bot.tree.command(name="todos", description="Return all in-memory pending tasks, optionally filtered by owner")
    @app_commands.describe(name="Optional owner name, equivalent to /todos mine <name>")
    async def todos(interaction: discord.Interaction, name: str | None = None):
        bot.notification_channel_id = interaction.channel_id
        tasks = bot.store.pending_tasks(name)
        heading = f"📌 Pending Tasks for {name}" if name else "📌 Pending Tasks"
        await send_text(interaction, heading + "\n" + format_action_items(tasks))

    @bot.tree.command(name="todos-mine", description="Return pending tasks assigned to a specific person")
    @app_commands.describe(name="Owner name")
    async def todos_mine(interaction: discord.Interaction, name: str):
        bot.notification_channel_id = interaction.channel_id
        tasks = bot.store.pending_tasks(name)
        await send_text(interaction, f"📌 Pending Tasks for {name}\n" + format_action_items(tasks))
