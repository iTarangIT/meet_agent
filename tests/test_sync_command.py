from datetime import datetime, timezone

from meetingops_agent.discord_bot import run_sync
from meetingops_agent.fireflies import FirefliesRateLimitError


class FakeOrch:
    def __init__(self, result):
        self.result = result
        self.calls = 0

    async def poll_once(self):
        self.calls += 1
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


async def test_run_sync_reports_posted_count():
    orch = FakeOrch(2)
    assert await run_sync(orch) == "✅ Synced: 2 new meeting(s) posted."
    assert orch.calls == 1


async def test_run_sync_reports_no_new_meetings():
    assert await run_sync(FakeOrch(0)) == "✅ No new meetings to post."


async def test_run_sync_reports_rate_limit():
    when = datetime(2026, 6, 29, 12, 0, tzinfo=timezone.utc)
    msg = await run_sync(FakeOrch(FirefliesRateLimitError("limited", when)))
    assert "rate limit" in msg.lower()
    assert "2026-06-29" in msg


async def test_run_sync_handles_none_orchestrator():
    assert "starting up" in await run_sync(None)
