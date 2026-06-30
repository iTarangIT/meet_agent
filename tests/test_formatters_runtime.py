from meetingops_agent.formatters import format_action_items, format_meeting
from meetingops_agent.models import ActionItem, MeetingAnalysis, Transcript
from meetingops_agent.runtime import RuntimeStore


def test_format_meeting_matches_required_english_template():
    analysis = MeetingAnalysis(
        meeting_id="m1",
        title="Sales Sync",
        date="2026-06-19 11:20 UTC",
        participants=["A", "B"],
        summary=[
            "Landing page development is complete.",
            "Authentication API integration is pending testing.",
        ],
        decisions=["The pilot was approved."],
        action_items=[
            ActionItem(
                owner="A",
                task="Send the proposal.",
                dueDate="Monday",
                meetingId="m1",
                confidence=1.0,
                evidence="A, please send the proposal by Monday.",
                discordMention="<@111>",
            ),
            ActionItem(
                owner="B",
                task="Review API logs.",
                dueDate="Not specified",
                meetingId="m1",
                confidence=0.95,
                evidence="B will review API logs.",
            ),
        ],
    )
    text = format_meeting(analysis)
    expected = (
        "📋 Meeting: Sales Sync\n"
        "📅 Date: 19/06/2026\n"
        "\n"
        "📝 Summary\n"
        "• Landing page development is complete.\n"
        "• Authentication API integration is pending testing.\n"
        "\n"
        "📌 Tasks\n"
        "\n"
        "👤 <@111>\n"
        "• Send the proposal — by Monday\n"
        "\n"
        "👤 B\n"
        "• Review API logs — no deadline"
    )
    assert text == expected
    assert "**" not in text
    assert "⚠️" not in text
    assert "Confidence:" not in text
    assert "Key Decisions" not in text


def test_format_meeting_no_decisions_or_tasks_uses_required_text():
    analysis = MeetingAnalysis(
        meeting_id="m2",
        title="No Tasks",
        date="2026-06-25 10:20 UTC",
        participants=["Rushikesh"],
        summary=["Status was discussed."],
    )
    text = format_meeting(analysis)
    assert "📅 Date: 25/06/2026" in text
    assert "• Status was discussed." in text
    assert '"No action items were assigned during this meeting."' in text
    assert "Key Decisions" not in text
    assert "👥 Participants" not in text


def test_runtime_store_tracks_latest_tasks_and_searches_transcripts():
    store = RuntimeStore()
    transcript = Transcript(id="m1", title="CRM Meeting", date=None, participants=[], text="Dealer onboarding and API integration")
    analysis = MeetingAnalysis(
        meeting_id="m1",
        title="CRM Meeting",
        date=None,
        participants=[],
        summary=["Discussed dealer onboarding"],
        action_items=[
            ActionItem(
                "Priya",
                "Contact dealers.",
                "Not specified",
                "m1",
                confidence=0.9,
                evidence="Priya needs to contact dealers.",
            )
        ],
    )
    store.add(transcript, analysis)
    assert store.latest == analysis
    assert store.pending_tasks("priya")[0].task == "Contact dealers."
    assert store.search("integration") == [analysis]
    formatted = format_action_items(store.pending_tasks())
    assert "👤 Priya" in formatted
    assert "• Contact dealers — no deadline" in formatted
