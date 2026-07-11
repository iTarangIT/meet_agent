from __future__ import annotations

import re
from datetime import datetime, timezone

from .models import ActionItem, MeetingAnalysis, Task


def truncate_discord(text: str, limit: int = 1900) -> str:
    return text if len(text) <= limit else text[: limit - 20].rstrip() + "\n...truncated"


NO_TASKS = "🗒️ No action items were assigned in this meeting."
NO_NEW_MEETINGS = "✅ No new meetings since the last digest — nothing to assign."


def format_meeting_messages(analysis: MeetingAnalysis, limit: int = 1900) -> list[str]:
    """Render a meeting as Discord messages: a header, then one message per owner.

    Owners are grouped into project sub-sections. A person whose list overflows
    `limit` is split at a project boundary (never mid-list), with the project
    heading repeated as "(cont.)".
    """
    header = f"📋 Tasks from: {analysis.title} — {_format_date_ddmmyyyy(analysis.date)}"
    if not analysis.action_items:
        return [f"{header}\n\n{NO_TASKS}"]
    messages = [header]
    for owner_key, items in _group_items_by_owner(analysis.action_items):
        messages.extend(_owner_messages(owner_key, items, limit))
    return messages


def format_digest_messages(analyses: list[MeetingAnalysis], limit: int = 1900) -> list[str]:
    """The 9:30 post: action items of every meeting since the last digest."""
    if not analyses:
        return [NO_NEW_MEETINGS]
    messages: list[str] = []
    for analysis in analyses:
        messages.extend(format_meeting_messages(analysis, limit))
    return messages


def meeting_choices(
    analyses: list[MeetingAnalysis], open_counts: dict[str, int] | None = None
) -> list[tuple[str, str, str]]:
    """(label, description, meeting_id) per meeting, for the /meeting latest picker.

    Discord caps a select option's label at 100 chars and its description at 100.
    """
    counts = open_counts or {}
    choices: list[tuple[str, str, str]] = []
    for analysis in analyses:
        total = len(analysis.action_items)
        open_count = counts.get(analysis.meeting_id, total)
        owners = len({item.discordMention or item.owner for item in analysis.action_items})
        detail = f"{_format_date_ddmmyyyy(analysis.date)} · {open_count} open task(s) · {owners} owner(s)"
        choices.append((_cap(analysis.title or "Untitled meeting", 100), _cap(detail, 100), analysis.meeting_id))
    return choices


def _cap(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _group_items_by_owner(items: list[ActionItem]) -> list[tuple[str, list[ActionItem]]]:
    groups: dict[str, list[ActionItem]] = {}
    order: list[str] = []
    for item in items:
        key = item.discordMention or item.owner
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(item)
    return [(key, groups[key]) for key in order]


def _owner_sections(items: list[ActionItem]) -> list[tuple[str | None, list[str]]]:
    """Project sections for one owner, in first-seen order; unprojected items first."""
    sections: dict[str | None, list[str]] = {}
    order: list[str | None] = []
    for item in items:
        project = (item.project or "").strip() or None
        if project not in sections:
            sections[project] = []
            order.append(project)
        sections[project].append(f"• {_clean_task(item.task)}.")
    order.sort(key=lambda project: project is not None)  # stable: None first
    return [(project, sections[project]) for project in order]


def _owner_messages(owner_key: str, items: list[ActionItem], limit: int) -> list[str]:
    head = f"👤 {owner_key}"
    cont = f"{head} (cont.)"
    messages: list[str] = []
    current = head

    for project, lines in _owner_sections(items):
        heading = f"**{project}**" if project else None
        budget = limit - len(cont) - (len(heading) + 4 if heading else 0) - 4
        for index, chunk in enumerate(_split_lines(lines, budget)):
            block_lines = ([f"{heading} (cont.)" if index else heading] if heading else []) + chunk
            block = "\n\n" + "\n".join(block_lines)
            if len(current) + len(block) > limit and current != head:
                messages.append(current)
                current = cont
            current += block

    messages.append(current)
    return messages


def _split_lines(lines: list[str], budget: int) -> list[list[str]]:
    """Break bullet lines into groups that each fit within `budget` characters."""
    budget = max(budget, 200)
    chunks: list[list[str]] = []
    chunk: list[str] = []
    size = 0
    for line in lines:
        if chunk and size + len(line) + 1 > budget:
            chunks.append(chunk)
            chunk, size = [], 0
        chunk.append(line)
        size += len(line) + 1
    if chunk:
        chunks.append(chunk)
    return chunks


def format_summary_and_decisions(analysis: MeetingAnalysis) -> str:
    return "\n\n".join(
        [
            f"📋 Meeting: {analysis.title}",
            f"📅 Date: {_format_date_ddmmyyyy(analysis.date)}",
            "📝 Summary\n\n" + _bullet_block(analysis.summary, "No summary was recorded."),
            "✅ Key Decisions\n\n" + _bullet_block(analysis.decisions, "No formal decisions were recorded."),
        ]
    )


ALL_CLEAR = "✅ No open tasks — all clear!"


def format_open_tasks(tasks: list[Task]) -> str:
    """Open tasks grouped owner -> project, each line carrying its [#id] (used by /todos)."""
    if not tasks:
        return ALL_CLEAR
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
        for project, project_tasks in _tasks_by_project(groups[key]):
            if project:
                lines.append(f"**{project}**")
            lines.extend(_open_task_line(task) for task in project_tasks)
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def _tasks_by_project(tasks: list[Task]) -> list[tuple[str | None, list[Task]]]:
    groups: dict[str | None, list[Task]] = {}
    order: list[str | None] = []
    for task in tasks:
        project = (task.project or "").strip() or None
        if project not in groups:
            groups[project] = []
            order.append(project)
        groups[project].append(task)
    order.sort(key=lambda project: project is not None)  # stable: unprojected first
    return [(project, groups[project]) for project in order]


def _open_task_line(task: Task) -> str:
    line = f"• [#{task.id}] {_clean_task(task.task)}"
    if task.due_label and task.due_label != "Not specified":
        line += f" — by {task.due_label}"
    if task.constraint and task.constraint.strip():
        line += f"; {task.constraint.strip()}"
    return line


def _clean_task(task: str) -> str:
    return task.strip().rstrip(".")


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
