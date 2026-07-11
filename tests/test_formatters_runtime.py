from meetingops_agent.formatters import format_meeting_messages, format_open_tasks
from meetingops_agent.models import ActionItem, MeetingAnalysis, Transcript
from meetingops_agent.runtime import RuntimeStore


def test_format_meeting_messages_match_the_required_template():
    analysis = MeetingAnalysis(
        meeting_id="m1",
        title="Sales Sync",
        date="2026-06-19 11:20 UTC",
        participants=["A", "B"],
        summary=["Landing page development is complete."],
        decisions=["The pilot was approved."],
        action_items=[
            ActionItem(
                owner="A", task="Send the proposal.", dueDate="Monday", meetingId="m1",
                confidence=1.0, evidence="", discordMention="<@111>", project="Sales",
            ),
            ActionItem(
                owner="B", task="Review API logs.", dueDate="Not specified", meetingId="m1",
                confidence=1.0, evidence="", project="Platform",
            ),
        ],
    )
    messages = format_meeting_messages(analysis)
    assert messages == [
        "📋 Tasks from: Sales Sync — 19/06/2026",
        "👤 <@111>\n\n**Sales**\n• Send the proposal.",
        "👤 B\n\n**Platform**\n• Review API logs.",
    ]
    body = "\n".join(messages)
    # The meeting post is action-items only: no summary, no decisions, no dates on tasks.
    assert "Summary" not in body
    assert "Key Decisions" not in body
    assert "by Monday" not in body
    assert "Confidence:" not in body


def test_runtime_store_tracks_latest_tasks_and_searches_transcripts():
    store = RuntimeStore()
    transcript = Transcript(
        id="m1", title="CRM Meeting", date=None, participants=[],
        text="Dealer onboarding and API integration",
    )
    analysis = MeetingAnalysis(
        meeting_id="m1",
        title="CRM Meeting",
        date=None,
        participants=[],
        summary=["Discussed dealer onboarding"],
        action_items=[
            ActionItem(
                "Priya", "Contact dealers.", "Not specified", "m1",
                confidence=1.0, evidence="", project="CRM",
            )
        ],
    )
    store.add(transcript, analysis)
    assert store.latest == analysis
    assert store.pending_tasks("priya")[0].task == "Contact dealers."
    assert store.search("integration") == [analysis]
    formatted = format_open_tasks(store.open_tasks())
    assert "👤 Priya" in formatted
    assert "**CRM**" in formatted
    assert "• [#1] Contact dealers" in formatted
