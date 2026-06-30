from __future__ import annotations

import re
from datetime import date, datetime, timezone

from .models import ActionItem, MeetingAnalysis, Task

def truncate_discord(text: str, limit: int = 1900) -> str:
    return text if len(text) <= limit else text[: limit - 20].rstrip() + "\n...truncated"


def format_meeting(analysis: MeetingAnalysis) -> str:
    summary = _bullet_lines(analysis.summary, "No summary was recorded.")
    return "\n".join(
        [
            f"📋 Meeting: {analysis.title}",
            f"📅 Date: {_format_date_ddmmyyyy(analysis.date)}",
            "",
            "📝 Summary",
            summary,
            "",
            "📌 Tasks",
            "",
            format_action_items(analysis.action_items),
        ]
    )


def format_summary_and_decisions(analysis: MeetingAnalysis) -> str:
    return "\n\n".join(
        [
            f"📋 Meeting: {analysis.title}",
            f"📅 Date: {_format_date_ddmmyyyy(analysis.date)}",
            "📝 Summary\n\n" + _bullet_block(analysis.summary, "No summary was recorded."),
            "✅ Key Decisions\n\n" + _bullet_block(analysis.decisions, "No formal decisions were recorded."),
        ]
    )


def format_action_items(items: list[ActionItem]) -> str:
    trusted = [item for item in items if item.confidence >= 0.85 and item.evidence]
    if not trusted:
        return '"No action items were assigned during this meeting."'
    groups: dict[str, list[ActionItem]] = {}
    order: list[str] = []
    for item in trusted:
        key = item.discordMention or item.owner
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(item)
    blocks = []
    for key in order:
        lines = [f"👤 {key}"]
        lines.extend(_task_line(item) for item in groups[key])
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def _task_line(item: ActionItem) -> str:
    timeline = f"by {item.dueDate}" if item.dueDate and item.dueDate != "Not specified" else "no deadline"
    task = item.task.strip().rstrip(".")
    line = f"• {task} — {timeline}"
    if item.constraint and item.constraint.strip():
        line += f"; {item.constraint.strip()}"
    return line


ALL_CLEAR = "✅ No open tasks — all clear!"


def format_open_tasks(tasks: list[Task]) -> str:
    """Render open tasks grouped per owner with a [#id] prefix (used by /todos)."""
    if not tasks:
        return "✅ No open tasks."
    return _group_by_owner(tasks, _open_task_line)


def format_digest(tasks: list[Task], today: date) -> str:
    """Render the morning accountability digest, bucketed by urgency."""
    if not tasks:
        return ALL_CLEAR

    overdue: list[Task] = []
    due_today: list[Task] = []
    this_week: list[Task] = []
    upcoming: list[Task] = []
    no_deadline: list[Task] = []
    end_of_week = _add_days(today, 6 - today.weekday())  # the coming Sunday

    for task in tasks:
        due = _parse_iso(task.due_date)
        if due is None:
            no_deadline.append(task)
        elif due < today:
            overdue.append(task)
        elif due == today:
            due_today.append(task)
        elif due <= end_of_week:
            this_week.append(task)
        else:
            upcoming.append(task)

    sections = [f"📌 Open tasks — {today.strftime('%d/%m/%Y')}"]
    for header, bucket, line_fn in (
        ("⚠️ Overdue", overdue, lambda t: _digest_line(t, today, overdue=True)),
        ("📅 Due today", due_today, lambda t: _digest_line(t, today)),
        ("🗓️ This week", this_week, lambda t: _digest_line(t, today)),
        ("📆 Upcoming", upcoming, lambda t: _digest_line(t, today)),
        ("🗒️ No deadline", no_deadline, lambda t: _digest_line(t, today)),
    ):
        if bucket:
            sections.append(header + "\n" + _group_by_owner(bucket, line_fn))
    return "\n\n".join(sections)


def _group_by_owner(tasks: list[Task], line_fn) -> str:
    groups: dict[str, list[Task]] = {}
    order: list[str] = []
    for task in tasks:
        key = task.discord_mention or task.owner
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(task)
    blocks = []
    for key in order:
        lines = [f"👤 {key}"]
        lines.extend(line_fn(task) for task in groups[key])
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def _open_task_line(task: Task) -> str:
    timeline = (
        f"by {task.due_label}"
        if task.due_label and task.due_label != "Not specified"
        else "no deadline"
    )
    line = f"• [#{task.id}] {_clean_task(task.task)} — {timeline}"
    if task.constraint and task.constraint.strip():
        line += f"; {task.constraint.strip()}"
    return line


def _digest_line(task: Task, today: date, overdue: bool = False) -> str:
    due = _parse_iso(task.due_date)
    if due is None:
        suffix = "no deadline"
    elif overdue:
        days = (today - due).days
        suffix = f"due {due.strftime('%d/%m')} ({days} day{'s' if days != 1 else ''} late)"
    else:
        suffix = f"due {due.strftime('%d/%m')}"
    return f"• [#{task.id}] {_clean_task(task.task)} — {suffix}"


def _clean_task(task: str) -> str:
    return task.strip().rstrip(".")


def _add_days(value: date, days: int) -> date:
    from datetime import timedelta

    return value + timedelta(days=days)


def _parse_iso(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _bullet_lines(items: list[str], empty: str) -> str:
    values = [item.strip() for item in items if item and item.strip()]
    if not values:
        values = [empty]
    return "\n".join(f"• {item}" for item in values)


def format_transcript(analysis: MeetingAnalysis) -> str:
    if analysis.transcript_link:
        return f"Transcript: {analysis.transcript_link}"
    return "Transcript excerpt:\n" + (analysis.transcript_excerpt or "No transcript text available.")[:1500]


def _bullet_block(items: list[str], empty: str) -> str:
    values = [item.strip() for item in items if item and item.strip()]
    if not values:
        values = [empty]
    return "\n\n".join(f"• {item}" for item in values)


def _format_date_ddmmyyyy(value: str | None) -> str:
    if not value:
        return "Not specified"
    text = value.strip()
    for fmt in ("%Y-%m-%d %H:%M UTC", "%Y-%m-%d", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            return datetime.strptime(text, fmt).strftime("%d/%m/%Y")
        except ValueError:
            pass
    match = re.search(r"(\d{4})-(\d{2})-(\d{2})", text)
    if match:
        year, month, day = match.groups()
        return f"{day}/{month}/{year}"
    try:
        numeric = float(text)
        if numeric > 10_000_000_000:
            numeric /= 1000
        return datetime.fromtimestamp(numeric, tz=timezone.utc).strftime("%d/%m/%Y")
    except ValueError:
        return text
