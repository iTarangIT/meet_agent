import pytest

from meetingops_agent.analyzer import TranscriptAnalyzer
from meetingops_agent.fireflies import FirefliesRateLimitError
from meetingops_agent.models import Transcript
from meetingops_agent.orchestrator import MeetingOpsOrchestrator
from meetingops_agent.runtime import RuntimeStore
from meetingops_agent.store import MeetingStore


class FakeFireflies:
    def __init__(self, rate_limit_on_get=False):
        self.get_calls = 0
        self.rate_limit_on_get = rate_limit_on_get

    async def list_completed_transcripts(self, limit=5):
        self.last_limit = limit
        return [{"id": "m1", "title": "Ops"}, {"id": "m1", "title": "Ops duplicate"}]

    async def get_transcript(self, transcript_id):
        self.get_calls += 1
        if self.rate_limit_on_get:
            raise FirefliesRateLimitError("rate limited")
        return Transcript(
            id=transcript_id, title="Ops", date=None,
            participants=["Aditya"], text="Aditya will build the API by Friday.",
        )


async def test_poll_once_dedupes_and_posts_once_in_new_format():
    messages = []
    fireflies = FakeFireflies()
    orch = MeetingOpsOrchestrator(
        fireflies=fireflies, analyzer=TranscriptAnalyzer(), store=RuntimeStore(),
        notify=lambda message: messages.append(message),
    )
    assert await orch.poll_once() == 1
    assert await orch.poll_once() == 0
    assert fireflies.get_calls == 1
    # A meeting posts as a run of messages: header, then one per owner.
    assert messages[0].startswith("📋 Tasks from: Ops")
    assert "👤 Aditya" in messages[1]
    assert "• Build the API." in messages[1]
    assert all("🚨" not in message for message in messages)


async def test_rate_limit_from_get_transcript_propagates():
    fireflies = FakeFireflies(rate_limit_on_get=True)
    orch = MeetingOpsOrchestrator(
        fireflies=fireflies, analyzer=TranscriptAnalyzer(), store=RuntimeStore(),
        notify=lambda message: None,
    )
    with pytest.raises(FirefliesRateLimitError):
        await orch.poll_once()


async def test_unposted_meeting_is_retried_next_poll_without_reanalysis(tmp_path):
    store = MeetingStore(str(tmp_path / "m.db"))
    rt = RuntimeStore(store=store)
    fireflies = FakeFireflies()
    calls = {"n": 0}

    def flaky_notify(message):
        calls["n"] += 1
        if calls["n"] == 1:
            return False  # undeliverable on first attempt
        return True

    orch = MeetingOpsOrchestrator(
        fireflies=fireflies, analyzer=TranscriptAnalyzer(), store=rt, notify=flaky_notify,
    )
    # First poll: analysis persisted, post reports undelivered -> stays unposted.
    await orch.poll_once()
    assert rt.unposted_analyses() != []
    assert fireflies.get_calls == 1
    # Second poll: retried from store, now delivered, no re-analysis.
    await orch.poll_once()
    assert rt.unposted_analyses() == []
    assert fireflies.get_calls == 1
