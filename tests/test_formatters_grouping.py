from meetingops_agent.formatters import format_action_items, format_meeting
from meetingops_agent.models import ActionItem, MeetingAnalysis


def test_tasks_group_under_one_owner_header_with_constraint_and_timeline():
    items = [
        ActionItem("Aditya", "Build the API.", "Friday", "m1", 0.95, "ev1", "<@111>", constraint="after DB schema is finalized"),
        ActionItem("Aditya", "Write tests.", "Monday", "m1", 0.95, "ev2", "<@111>"),
        ActionItem("Kartik", "Deploy staging.", "Not specified", "m1", 0.95, "ev3", "<@222>"),
    ]
    out = format_action_items(items)
    expected = (
        "👤 <@111>\n"
        "• Build the API — by Friday; after DB schema is finalized\n"
        "• Write tests — by Monday\n"
        "\n"
        "👤 <@222>\n"
        "• Deploy staging — no deadline"
    )
    assert out == expected


def test_no_trusted_items_returns_required_text():
    assert format_action_items([]) == '"No action items were assigned during this meeting."'
    low = [ActionItem("A", "x", "Friday", "m1", 0.5, "ev")]
    assert format_action_items(low) == '"No action items were assigned during this meeting."'


def test_format_meeting_is_lean_no_decisions_blockers_participants():
    analysis = MeetingAnalysis(
        meeting_id="m1", title="Sprint Sync", date="2026-06-29 10:00 UTC",
        participants=["Aditya", "Kartik"],
        summary=["Reviewed API progress", "Agreed to ship staging"],
        decisions=["Ship it"], blockers=["CRM creds missing"],
        action_items=[ActionItem("Aditya", "Build the API.", "Friday", "m1", 0.95, "ev1", "<@111>")],
    )
    out = format_meeting(analysis)
    expected = (
        "📋 Meeting: Sprint Sync\n"
        "📅 Date: 29/06/2026\n"
        "\n"
        "📝 Summary\n"
        "• Reviewed API progress\n"
        "• Agreed to ship staging\n"
        "\n"
        "📌 Tasks\n"
        "\n"
        "👤 <@111>\n"
        "• Build the API — by Friday"
    )
    assert out == expected
    assert "Key Decisions" not in out
    assert "Blockers" not in out
    assert "Participants" not in out
    assert "Evidence" not in out
