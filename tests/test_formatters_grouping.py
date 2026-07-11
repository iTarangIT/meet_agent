from meetingops_agent.formatters import format_meeting_messages
from meetingops_agent.models import ActionItem, MeetingAnalysis


def test_tasks_group_under_one_owner_message_per_person():
    analysis = MeetingAnalysis(
        meeting_id="m1", title="Sprint Sync", date="2026-06-29 10:00 UTC",
        participants=["Aditya", "Kartik"],
        action_items=[
            ActionItem("Aditya", "Build the API.", "Friday", "m1", 1.0, "", "<@111>", project="Platform"),
            ActionItem("Aditya", "Write tests.", "Monday", "m1", 1.0, "", "<@111>", project="Platform"),
            ActionItem("Kartik", "Deploy staging.", "Not specified", "m1", 1.0, "", "<@222>", project="Infra"),
        ],
    )
    messages = format_meeting_messages(analysis)
    assert messages == [
        "📋 Tasks from: Sprint Sync — 29/06/2026",
        "👤 <@111>\n\n**Platform**\n• Build the API.\n• Write tests.",
        "👤 <@222>\n\n**Infra**\n• Deploy staging.",
    ]


def test_meeting_post_is_action_items_only():
    analysis = MeetingAnalysis(
        meeting_id="m1", title="Sprint Sync", date="2026-06-29 10:00 UTC",
        participants=["Aditya", "Kartik"],
        summary=["Reviewed API progress"],
        decisions=["Ship it"], blockers=["CRM creds missing"],
        action_items=[ActionItem("Aditya", "Build the API.", "Friday", "m1", 1.0, "", "<@111>")],
    )
    out = "\n".join(format_meeting_messages(analysis))
    for absent in ("Summary", "Key Decisions", "Blockers", "Participants", "Evidence", "by Friday", "[#"):
        assert absent not in out
