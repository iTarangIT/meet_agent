from datetime import date

from meetingops_agent.formatters import ALL_CLEAR, format_digest, format_meeting, format_open_tasks
from meetingops_agent.models import ActionItem, MeetingAnalysis, Task

TODAY = date(2026, 6, 30)  # a Tuesday


def _task(id, owner, task, due_date, due_label="x", mention=None, status="pending"):
    return Task(
        id=id, source="manual", meeting_id=None, ordinal=None, owner=owner,
        task=task, due_label=due_label, due_date=due_date, constraint=None,
        discord_mention=mention, status=status, created_at=None,
    )


def test_empty_digest_is_all_clear():
    assert format_digest([], TODAY) == ALL_CLEAR


def test_overdue_shows_days_late():
    text = format_digest([_task(3, "Aditya", "Call vendor", "2026-06-27")], TODAY)
    assert "⚠️ Overdue" in text
    assert "3 days late" in text
    assert "[#3]" in text


def test_all_buckets_present_and_ordered():
    tasks = [
        _task(1, "A", "overdue task", "2026-06-27"),
        _task(2, "B", "today task", "2026-06-30"),
        _task(3, "C", "this week task", "2026-07-02"),
        _task(4, "D", "upcoming task", "2026-07-10"),
        _task(5, "E", "someday task", None),
    ]
    text = format_digest(tasks, TODAY)
    order = [
        text.index("⚠️ Overdue"),
        text.index("📅 Due today"),
        text.index("🗓️ This week"),
        text.index("📆 Upcoming"),
        text.index("🗒️ No deadline"),
    ]
    assert order == sorted(order)


def test_digest_groups_and_mentions_owner():
    tasks = [_task(7, "Kartik", "Ship it", "2026-06-30", mention="<@555>")]
    text = format_digest(tasks, TODAY)
    assert "👤 <@555>" in text


def test_format_open_tasks_has_id_prefix():
    text = format_open_tasks([_task(9, "Priya", "Do thing", None, due_label="Not specified")])
    assert "👤 Priya" in text
    assert "• [#9] Do thing — no deadline" in text


def test_format_meeting_stays_id_free():
    analysis = MeetingAnalysis(
        meeting_id="m1", title="Sync", date="2026-06-30 10:00 UTC", participants=["Aditya"],
        summary=["did stuff"],
        action_items=[ActionItem("Aditya", "Build it", "Friday", "m1", 0.95, "Aditya will build it.")],
    )
    text = format_meeting(analysis)
    assert "[#" not in text
